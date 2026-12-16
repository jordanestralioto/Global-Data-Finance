"""Retry-After parsing accepts both HTTP forms and rejects unsafe values."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from globaldatafinance.brazil.cvm.ingestion import http_retry

pytestmark = pytest.mark.unit

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _fixed_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(http_retry, 'utc_now', lambda: NOW)


@pytest.mark.parametrize(
    ('header', 'expected'),
    [
        ('120', 120.0),
        ('0', 0.0),
        (' 7 ', 7.0),
        ('Thu, 01 Jan 2026 12:02:00 GMT', 120.0),
        ('Thursday, 01-Jan-26 12:02:00 GMT', 120.0),
        ('Thu Jan  1 12:02:00 2026', 120.0),
        ('Thu, 01 Jan 2026 11:00:00 GMT', 0.0),
        ('999999999999999999', 999999999999999999.0),
        ('00000000000000000360', 360.0),
        ('0' * 40 + '7', 7.0),
        ('\t7\t', 7.0),
        ('Thu, 01 Jan 2026 12:01:60 GMT', 120.0),
        ('Thu Jan 01 12:02:00 2026', 120.0),
    ],
)
def test_valid_retry_after_returns_the_requested_seconds(
    header: str, expected: float
) -> None:
    """Seconds, even zero-padded, and the three GMT HTTP-date forms count."""
    assert http_retry.parse_retry_after(header) == pytest.approx(expected)


@pytest.mark.parametrize(
    'header',
    [
        None,
        '',
        '   ',
        '-5',
        '+5',
        '1.5',
        '1e3',
        'soon',
        '١٢٠',
        '9' * 19,
        'Thu, 32 Jan 2026 12:02:00 GMT',
        '1' + '0' * 18,
        '\u00a0120',
        'Thu, 01 Jan 2026 12:02:00 XYZ',
        'Thu, 01 Jan 2026 12:02:00 UTC',
        'Thu, 01 Jan 2026 12:02:00 +0000',
        '01 Jan 2026 12:02:00 GMT',
        'thu, 01 jan 2026 12:02:00 gmt',
        'Thu, 1 Jan 2026 12:02:00 GMT',
        'Fri, 01 Jan 2026 12:02:00 GMT',
        'Thu, 01 Jan 2026 12:02:61 GMT',
        'Thu, 01 Jan 2026 24:00:00 GMT',
        'Thursday, 01-Jan-2026 12:02:00 GMT',
        'Thu, 01 Jan 2026 12:02:00 GMT later',
        'Thu Jan  1 12:02:00 2026 GMT',
        'Fri, 31 Dec 9999 23:59:60 GMT',
    ],
)
def test_invalid_or_negative_retry_after_is_ignored(
    header: str | None,
) -> None:
    """Signed, fractional, non-ASCII, and other date forms are None."""
    assert http_retry.parse_retry_after(header) is None


@pytest.mark.parametrize(
    ('header', 'expected'),
    [
        (
            'Wednesday, 01-Jan-76 12:00:00 GMT',
            (datetime(2076, 1, 1, 12, tzinfo=UTC) - NOW).total_seconds(),
        ),
        ('Wednesday, 01-Jan-76 12:00:01 GMT', None),
        ('Thursday, 01-Jan-76 12:00:01 GMT', 0.0),
        ('Saturday, 01-Jan-77 12:00:00 GMT', 0.0),
    ],
)
def test_rfc850_years_are_read_at_most_fifty_years_ahead(
    header: str, expected: float | None
) -> None:
    """A date over 50 years ahead, by one second, is of the past century.

    1 January 2076 is a Wednesday, and 1 January 1976 is a Thursday.
    """
    assert http_retry.parse_retry_after(header) == expected


def test_requested_wait_reads_only_network_evidence() -> None:
    """Only translated network failures can carry a server wait."""
    from globaldatafinance.macro_exceptions import NetworkError

    error = NetworkError('DFP_2024', 'busy', retry_after_seconds=30.0)

    assert http_retry.requested_wait(error) == 30.0
    assert http_retry.requested_wait(OSError('disk')) is None
