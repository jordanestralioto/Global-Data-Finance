"""CVM HTTP retries distinguish permanent statuses from transient failures."""

from __future__ import annotations

import io
import zipfile
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest

from globaldatafinance import DownloadFailureCVM, FailureKind
from globaldatafinance.brazil.cvm.ingestion import http as cvm_http
from globaldatafinance.brazil.cvm.ingestion import http_retry as cvm_http_retry
from globaldatafinance.brazil.cvm.ingestion.http import CvmDownloadAdapter
from globaldatafinance.brazil.cvm.ingestion.models import StagedDownloadCVM
from tests.support.fake_http import install_mock_http_transport

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.mark.parametrize('status', [400, 401, 403, 404, 410, 501, 505])
async def test_permanent_http_status_never_waits_or_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    """Permanent errors keep their status and leave the existing ZIP intact."""
    attempts = 0

    def respond(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(status)

    install_mock_http_transport(monkeypatch, respond)
    sleep = AsyncMock()
    monkeypatch.setattr(cvm_http.asyncio, 'sleep', sleep)
    target = tmp_path / 'source.zip'
    target.write_bytes(b'previous archive')
    adapter = CvmDownloadAdapter(None)

    failure = await adapter._download_with_retry(
        'https://example.test/unavailable.zip', str(target), 'DFP', '2024'
    )

    assert isinstance(failure, DownloadFailureCVM)
    assert failure.kind is FailureKind.NETWORK
    assert failure.http_status == status
    assert 'NetworkError' in failure.message
    assert str(status) in failure.message
    assert attempts == 1
    sleep.assert_not_awaited()
    assert target.read_bytes() == b'previous archive'
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize('status', [408, 429, 500, 502, 503, 504])
async def test_transient_http_status_uses_the_configured_retry_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    """Transient HTTP errors retain three attempts for two allowed retries."""
    attempts = 0

    def respond(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(status)

    install_mock_http_transport(monkeypatch, respond)
    sleep = AsyncMock()
    monkeypatch.setattr(cvm_http.asyncio, 'sleep', sleep)
    adapter = CvmDownloadAdapter(None, max_retries=2)
    target = tmp_path / 'source.zip'

    failure = await adapter._download_with_retry(
        'https://example.test/source.zip', str(target), 'DFP', '2024'
    )

    assert isinstance(failure, DownloadFailureCVM)
    assert failure.http_status == status
    assert str(status) in failure.message
    assert attempts == 3
    assert sleep.await_count == 2
    assert list(tmp_path.iterdir()) == []


def _zip_payload() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        archive.writestr('data.csv', 'id;value\n1;10\n')
    return buffer.getvalue()


@pytest.mark.parametrize(
    'header',
    [
        '120',
        'Thu, 01 Jan 2026 00:02:00 GMT',
        'Thursday, 01-Jan-26 00:02:00 GMT',
    ],
)
async def test_retry_after_is_returned_without_waiting_when_retries_are_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, header: str
) -> None:
    """Zero retries return the server wait at once, in both header forms."""
    attempts = 0

    def respond(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(429, headers={'Retry-After': header})

    install_mock_http_transport(monkeypatch, respond)
    monkeypatch.setattr(
        cvm_http_retry,
        'utc_now',
        lambda: datetime(2026, 1, 1, tzinfo=UTC),
    )
    sleep = AsyncMock()
    monkeypatch.setattr(cvm_http.asyncio, 'sleep', sleep)
    adapter = CvmDownloadAdapter(None, max_retries=0)

    failure = await adapter._download_with_retry(
        'https://example.test/source.zip',
        str(tmp_path / 'source.zip'),
        'DFP',
        '2024',
    )

    assert isinstance(failure, DownloadFailureCVM)
    assert failure.kind is FailureKind.NETWORK
    assert failure.retry_after_seconds == 120
    assert failure.http_status == 429
    assert failure.message.startswith('NetworkError: ')
    assert '429 Too Many Requests' in failure.message
    assert attempts == 1
    sleep.assert_not_awaited()
    assert list(tmp_path.iterdir()) == []


async def test_retry_after_delays_the_next_attempt_beyond_the_backoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One retry waits at least the requested 120 seconds before retrying."""
    attempts = 0
    payload = _zip_payload()

    def respond(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(429, headers={'Retry-After': '120'})
        return httpx.Response(200, content=payload)

    install_mock_http_transport(monkeypatch, respond)
    sleep = AsyncMock()
    monkeypatch.setattr(cvm_http.asyncio, 'sleep', sleep)
    adapter = CvmDownloadAdapter(None, max_retries=1)

    staged = await adapter._download_with_retry(
        'https://example.test/source.zip',
        str(tmp_path / 'source.zip'),
        'DFP',
        '2024',
    )

    assert isinstance(staged, StagedDownloadCVM)
    assert staged.transfer_complete is True
    assert staged.path is not None
    assert staged.path.read_bytes() == payload
    assert attempts == 2
    sleep.assert_awaited_once()
    assert sleep.await_args is not None
    assert sleep.await_args.args[0] >= 120


async def test_server_wait_above_the_limit_ends_attempts_without_retrying(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A wait above the limit is returned instead of retrying too early."""
    attempts = 0

    def respond(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(503, headers={'Retry-After': '3600'})

    install_mock_http_transport(monkeypatch, respond)
    sleep = AsyncMock()
    monkeypatch.setattr(cvm_http.asyncio, 'sleep', sleep)
    adapter = CvmDownloadAdapter(None, max_retries=3, max_retry_after=300)

    failure = await adapter._download_with_retry(
        'https://example.test/source.zip',
        str(tmp_path / 'source.zip'),
        'DFP',
        '2024',
    )

    assert isinstance(failure, DownloadFailureCVM)
    assert failure.retry_after_seconds == 3600
    assert failure.http_status == 503
    assert attempts == 1
    sleep.assert_not_awaited()


@pytest.mark.parametrize('header', [None, '-5', 'soon'])
async def test_missing_or_invalid_retry_after_keeps_the_backoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, header: str | None
) -> None:
    """Without a valid server wait, retries use only the jittered backoff."""
    attempts = 0

    def respond(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        headers = {} if header is None else {'Retry-After': header}
        return httpx.Response(503, headers=headers)

    install_mock_http_transport(monkeypatch, respond)
    sleep = AsyncMock()
    monkeypatch.setattr(cvm_http.asyncio, 'sleep', sleep)
    adapter = CvmDownloadAdapter(
        None, max_retries=1, initial_backoff=2.0, max_backoff=120.0
    )

    failure = await adapter._download_with_retry(
        'https://example.test/source.zip',
        str(tmp_path / 'source.zip'),
        'DFP',
        '2024',
    )

    assert isinstance(failure, DownloadFailureCVM)
    assert failure.retry_after_seconds is None
    assert attempts == 2
    assert sleep.await_args is not None
    assert 1.0 <= sleep.await_args.args[0] <= 3.0


@pytest.mark.parametrize(
    'raised',
    [
        httpx.ReadTimeout('read timed out'),
        httpx.ConnectError('name resolution failed'),
        httpx.RemoteProtocolError('Content-Length mismatch'),
    ],
)
async def test_transport_failures_are_network_without_a_server_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raised: Exception
) -> None:
    """Timeouts, DNS or TLS outages, and truncation never carry a wait."""

    def respond(_request: httpx.Request) -> httpx.Response:
        raise raised

    install_mock_http_transport(monkeypatch, respond)
    adapter = CvmDownloadAdapter(None, max_retries=0)

    failure = await adapter._download_with_retry(
        'https://example.test/source.zip',
        str(tmp_path / 'source.zip'),
        'DFP',
        '2024',
    )

    assert isinstance(failure, DownloadFailureCVM)
    assert failure.kind is FailureKind.NETWORK
    assert failure.retry_after_seconds is None
    assert failure.http_status is None
    assert list(tmp_path.iterdir()) == []


async def test_non_zip_success_body_is_a_retryable_network_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 297-byte HTTP 200 page is retried and never reaches the final name."""
    attempts = 0
    payload = _zip_payload()

    def respond(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(200, content=b'<html>' + b'x' * 291)
        return httpx.Response(200, content=payload)

    install_mock_http_transport(monkeypatch, respond)
    sleep = AsyncMock()
    monkeypatch.setattr(cvm_http.asyncio, 'sleep', sleep)
    adapter = CvmDownloadAdapter(None, max_retries=1)
    target = tmp_path / 'source.zip'

    staged = await adapter._download_with_retry(
        'https://example.test/source.zip', str(target), 'DFP', '2024'
    )

    assert isinstance(staged, StagedDownloadCVM)
    assert staged.path is not None
    assert staged.path.read_bytes() == payload
    assert attempts == 2
    assert sleep.await_count == 1
    assert not target.exists()
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        staged.path.name
    ]


async def test_body_without_a_zip_signature_fails_as_network_without_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without retries the non-ZIP body is a network failure and is removed."""

    def respond(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b'<html>maintenance</html>')

    install_mock_http_transport(monkeypatch, respond)
    adapter = CvmDownloadAdapter(None, max_retries=0)

    failure = await adapter._download_with_retry(
        'https://example.test/source.zip',
        str(tmp_path / 'source.zip'),
        'DFP',
        '2024',
    )

    assert isinstance(failure, DownloadFailureCVM)
    assert failure.kind is FailureKind.NETWORK
    assert 'is not a ZIP archive' in failure.message
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ('declares_length', 'status', 'complete'),
    [(True, 200, True), (False, 200, False), (True, 203, False)],
)
async def test_transfer_completeness_requires_http_200_and_a_declared_length(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    declares_length: bool,
    status: int,
    complete: bool,
) -> None:
    """Only HTTP 200 with a matched Content-Length proves a whole archive."""
    payload = _zip_payload()

    async def chunked_body() -> AsyncIterator[bytes]:
        yield payload

    def respond(_request: httpx.Request) -> httpx.Response:
        if declares_length:
            return httpx.Response(status, content=payload)
        return httpx.Response(status, content=chunked_body())

    install_mock_http_transport(monkeypatch, respond)
    adapter = CvmDownloadAdapter(None, max_retries=0)

    staged = await adapter._download_with_retry(
        'https://example.test/source.zip',
        str(tmp_path / 'source.zip'),
        'DFP',
        '2024',
    )

    assert isinstance(staged, StagedDownloadCVM)
    assert staged.transfer_complete is complete
    assert staged.path is not None
    assert staged.path.read_bytes() == payload
