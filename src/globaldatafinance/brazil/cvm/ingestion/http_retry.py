"""Translate CVM transport failures without retrying permanent rejections."""

from __future__ import annotations

from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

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


class UnexpectedResponseBodyError(Exception):
    """Report a successful HTTP response whose body is not a ZIP archive."""


def utc_now() -> datetime:
    """Return the current UTC time used to read HTTP-date waits."""
    return datetime.now(UTC)


def parse_retry_after(value: str | None) -> float | None:
    """Return the wait in seconds requested by a ``Retry-After`` header.

    The header accepts delay-seconds or an HTTP-date in the IMF-fixdate,
    RFC 850, or asctime form. A date in the past means no wait. Invalid,
    negative, signed, and absurdly long values are ignored and return
    ``None``; the parsed value itself is never capped.
    """
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    if text.isascii() and text.isdigit():
        if len(text) > _MAX_DELAY_DIGITS:
            return None
        return float(int(text))
    if text[0] in '+-':
        return None
    try:
        requested = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if requested.tzinfo is None:
        requested = requested.replace(tzinfo=UTC)
    return max(0.0, (requested - utc_now()).total_seconds())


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
