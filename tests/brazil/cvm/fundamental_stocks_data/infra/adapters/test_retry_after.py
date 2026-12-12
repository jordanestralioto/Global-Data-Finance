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
    ],
)
def test_valid_retry_after_returns_the_requested_seconds(
    header: str, expected: float
) -> None:
    """Delay-seconds and HTTP-dates convert to seconds; past dates are 0."""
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
    ],
)
def test_invalid_or_negative_retry_after_is_ignored(
    header: str | None,
) -> None:
    """Missing, signed, fractional, non-ASCII, and absurd values are None."""
    assert http_retry.parse_retry_after(header) is None


def test_requested_wait_reads_only_network_evidence() -> None:
    """Only translated network failures can carry a server wait."""
    from globaldatafinance.macro_exceptions import NetworkError

    error = NetworkError('DFP_2024', 'busy', retry_after_seconds=30.0)

    assert http_retry.requested_wait(error) == 30.0
    assert http_retry.requested_wait(OSError('disk')) is None
