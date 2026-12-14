"""Translate CVM transport failures without retrying permanent rejections."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

import httpx

from ....core import RetryStrategy
from ....macro_exceptions import (
    DownloadTimeoutError,
    NetworkError,
    SecurityError,
)
from .models import DownloadFailureCVM, FailureKind

_RETRYABLE_HTTP_STATUSES = frozenset({408, 429, 500, 502, 503, 504})
_MAX_DELAY_DIGITS = 18
_LONG_DAY_NAMES = (
    'Monday',
    'Tuesday',
    'Wednesday',
    'Thursday',
    'Friday',
    'Saturday',
    'Sunday',
)
_DAY_NAMES = tuple(name[:3] for name in _LONG_DAY_NAMES)
_MONTHS = (
    'Jan',
    'Feb',
    'Mar',
    'Apr',
    'May',
    'Jun',
    'Jul',
    'Aug',
    'Sep',
    'Oct',
    'Nov',
    'Dec',
)
_DAY_NAME = f'(?P<day_name>{"|".join(_DAY_NAMES)})'
_MONTH = f'(?P<month>{"|".join(_MONTHS)})'
_TIME = '(?P<hour>[0-9]{2}):(?P<minute>[0-9]{2}):(?P<second>[0-9]{2})'
_HTTP_DATES = (
    re.compile(
        rf'{_DAY_NAME}, (?P<day>[0-9]{{2}}) {_MONTH} (?P<year>[0-9]{{4}}) '
        rf'{_TIME} GMT'
    ),
    re.compile(
        rf'(?P<day_name>{"|".join(_LONG_DAY_NAMES)}), (?P<day>[0-9]{{2}})-'
        rf'{_MONTH}-(?P<year>[0-9]{{2}}) {_TIME} GMT'
    ),
    re.compile(
        rf'{_DAY_NAME} {_MONTH} (?P<day>[0-9]{{2}}| [0-9]) {_TIME} '
        r'(?P<year>[0-9]{4})'
    ),
)


class UnexpectedResponseBodyError(Exception):
    """Report a successful HTTP response whose body is not a ZIP archive."""


def utc_now() -> datetime:
    """Return the current UTC time used to read HTTP-date waits."""
    return datetime.now(UTC)


def parse_retry_after(value: str | None) -> float | None:
    """Return the wait in seconds requested by a ``Retry-After`` header.

    The header accepts delay-seconds, written only with ASCII digits and
    possibly leading zeros, or an RFC 9110 HTTP-date in the IMF-fixdate,
    RFC 850, or asctime form. A date in the past means no wait. Every other
    form, including signs, fractions, other time zones, and more than 18
    significant digits, is ignored and returns ``None``; the parsed value
    itself is never capped.
    """
    if value is None:
        return None
    text = value.strip(' \t')
    if text.isascii() and text.isdigit():
        digits = text.lstrip('0') or '0'
        if len(digits) > _MAX_DELAY_DIGITS:
            return None
        return float(int(digits))
    requested = _parse_http_date(text)
    if requested is None:
        return None
    return max(0.0, (requested - utc_now()).total_seconds())


def _parse_http_date(text: str) -> datetime | None:
    """Return the instant of one RFC 9110 HTTP-date, or ``None``.

    Matching is case-sensitive and every form is in GMT. The weekday must
    match the date, and second 60 is the leap second that ends its minute.
    """
    match = next(
        (
            found
            for pattern in _HTTP_DATES
            if (found := pattern.fullmatch(text))
        ),
        None,
    )
    if match is None:
        return None
    year = int(match['year'])
    rest = (
        _MONTHS.index(match['month']) + 1,
        int(match['day']),
        int(match['hour']),
        int(match['minute']),
        int(match['second']),
    )
    if len(match['year']) == 2:
        year = _rfc850_year(year, rest)
    month, day, hour, minute, second = rest
    try:
        minute_start = datetime(year, month, day, hour, minute, tzinfo=UTC)
        instant = minute_start + timedelta(seconds=second)
    except (ValueError, OverflowError):
        return None
    weekday = _DAY_NAMES.index(match['day_name'][:3])
    if second > 60 or minute_start.weekday() != weekday:
        return None
    return instant


def _rfc850_year(two_digits: int, rest: tuple[int, ...]) -> int:
    """Read a two-digit year as at most 50 years after the current instant.

    ``rest`` holds the month, day, hour, minute, and second of the date, so
    one second past that limit already belongs to the previous century.
    """
    now = utc_now()
    year = now.year - now.year % 100 + two_digits
    limit = (now.year + 50, *now.timetuple()[1:6])
    return year - 100 if (year, *rest) > limit else year


def classify_download_error(
    error: Exception,
    document_key: str,
    timeout: float,
    strategy: RetryStrategy,
) -> tuple[Exception, bool]:
    """Retain diagnostic types and classify permanent failures by type.

    HTTP statuses and security rejections are decided before the shared
    strategy reads message keywords, so a host or path never selects a retry.
    An HTTP error keeps its status and any valid ``Retry-After`` wait.
    """
    if isinstance(error, httpx.HTTPStatusError):
        response = error.response
        return (
            NetworkError(
                document_key,
                f'{type(error).__name__}: {error}',
                status_code=response.status_code,
                retry_after_seconds=parse_retry_after(
                    response.headers.get('retry-after')
                ),
            ),
            response.status_code in _RETRYABLE_HTTP_STATUSES,
        )
    if isinstance(error, SecurityError):
        return error, False
    if isinstance(error, UnexpectedResponseBodyError):
        return (
            NetworkError(document_key, f'{type(error).__name__}: {error}'),
            True,
        )
    if isinstance(error, (httpx.TimeoutException, TimeoutError)):
        translated: Exception = DownloadTimeoutError(document_key, timeout)
    elif isinstance(error, (httpx.RequestError, ConnectionError)):
        translated = NetworkError(
            document_key, f'{type(error).__name__}: {error}'
        )
    else:
        translated = error
    return translated, strategy.is_retryable(translated)


def transfer_failure(error: Exception) -> DownloadFailureCVM:
    """Classify the final error of a transfer attempt.

    Transport, HTTP, timeout, and HTTP safety rejections mean the complete
    archive was not received. Filesystem and every other failure are local.
    """
    message = f'{type(error).__name__}: {error}'
    if isinstance(error, NetworkError):
        return DownloadFailureCVM(
            kind=FailureKind.NETWORK,
            message=message,
            retry_after_seconds=error.retry_after_seconds,
            http_status=error.status_code,
        )
    if isinstance(error, (DownloadTimeoutError, SecurityError)):
        return DownloadFailureCVM(kind=FailureKind.NETWORK, message=message)
    return DownloadFailureCVM(kind=FailureKind.LOCAL, message=message)


def requested_wait(error: Exception) -> float | None:
    """Return the server-requested wait carried by a translated error."""
    if isinstance(error, NetworkError):
        return error.retry_after_seconds
    return None
