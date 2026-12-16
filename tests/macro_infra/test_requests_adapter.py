from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from pathlib import Path
from types import TracebackType
from typing import IO, Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from globaldatafinance.macro_exceptions import (
    DiskFullError,
    FileWriteError,
    PathPermissionError,
    SecurityError,
)
from globaldatafinance.macro_infra import RequestsAdapter
from tests.support.fake_http import FakeResponse, install_fake_http_client

pytestmark = pytest.mark.unit


def _staging_files(target: Path) -> list[Path]:
    return sorted(target.parent.glob(f'.{target.name}.*.part'))


class TestRequestsAdapterInitialization:
    def test_initialization_with_defaults(self):
        adapter = RequestsAdapter()
        assert adapter.timeout == 60.0
        assert adapter.max_redirects == 5
        assert adapter.verify is True
        assert adapter.http2 is False
        assert adapter.follow_redirects is True

    def test_initialization_with_custom_params(self):
        adapter = RequestsAdapter(
            timeout=120.0, max_redirects=10, verify=False, http2=True
        )
        assert adapter.timeout == 120.0
        assert adapter.max_redirects == 10
        assert adapter.verify is False
        assert adapter.http2 is True

    def test_initialization_can_disable_redirect_following(self):
        adapter = RequestsAdapter(follow_redirects=False)

        assert adapter.follow_redirects is False

    def test_initialization_without_default_headers(self):
        adapter = RequestsAdapter()

        assert adapter.default_headers is None

    def test_initialization_with_default_headers(self):
        adapter = RequestsAdapter(
            default_headers={'User-Agent': 'test-client/1.0'}
        )

        assert adapter.default_headers == {'User-Agent': 'test-client/1.0'}


class TestRequestsAdapterDownloadOptions:
    @staticmethod
    def _mock_stream_client(mock_client_class: MagicMock) -> MagicMock:
        mock_response = FakeResponse('https://example.com/file.zip', [b'ok'])

        @contextlib.asynccontextmanager
        async def fake_stream(*_args: object, **_kwargs: object):
            yield mock_response

        mock_client = AsyncMock()
        mock_client.__aenter__.return_value = mock_client
        mock_client.stream = MagicMock(side_effect=fake_stream)
        mock_client_class.return_value = mock_client
        return mock_client

    @pytest.mark.asyncio
    @patch('globaldatafinance.macro_infra.requests_adapter.httpx.AsyncClient')
    async def test_bounded_download_preserves_custom_headers_and_identity(
        self, mock_client_class, tmp_path
    ):
        mock_client = self._mock_stream_client(mock_client_class)
        headers = {'Authorization': 'Bearer token'}

        staging = await RequestsAdapter().async_download_to_staging_file(
            'https://example.com/file.zip',
            str(tmp_path / 'file.zip'),
            headers=headers,
            max_bytes=16,
        )
        try:
            call_headers = mock_client.stream.call_args.kwargs['headers']
            assert mock_client.stream.call_args.args[:2] == (
                'GET',
                'https://example.com/file.zip',
            )
            assert httpx.Headers(call_headers) == httpx.Headers(
                {
                    'Authorization': 'Bearer token',
                    'Accept-Encoding': 'identity',
                }
            )
            assert headers == {'Authorization': 'Bearer token'}
            assert staging.read_bytes() == b'ok'
        finally:
            staging.unlink(missing_ok=True)

    @pytest.mark.asyncio
    @patch('globaldatafinance.macro_infra.requests_adapter.httpx.AsyncClient')
    async def test_bounded_download_requests_identity_encoding_by_default(
        self, mock_client_class, tmp_path
    ):
        mock_client = self._mock_stream_client(mock_client_class)

        staging = await RequestsAdapter().async_download_to_staging_file(
            'https://example.com/file.zip',
            str(tmp_path / 'file.zip'),
            max_bytes=16,
        )
        try:
            assert mock_client.stream.call_args.kwargs['headers'] == {
                'accept-encoding': 'identity'
            }
            assert staging.read_bytes() == b'ok'
        finally:
            staging.unlink(missing_ok=True)

    @pytest.mark.asyncio
    @patch('globaldatafinance.macro_infra.requests_adapter.httpx.AsyncClient')
    async def test_download_propagates_configured_user_agent(
        self, mock_client_class, tmp_path
    ):
        mock_client = self._mock_stream_client(mock_client_class)
        adapter = RequestsAdapter(
            default_headers={'User-Agent': 'configured-client/1.0'}
        )

        staging = await adapter.async_download_to_staging_file(
            'https://example.com/file.zip',
            str(tmp_path / 'file.zip'),
            max_bytes=16,
        )
        try:
            assert httpx.Headers(
                mock_client.stream.call_args.kwargs['headers']
            ) == httpx.Headers(
                {
                    'User-Agent': 'configured-client/1.0',
                    'Accept-Encoding': 'identity',
                }
            )
        finally:
            staging.unlink(missing_ok=True)

    @pytest.mark.asyncio
    @patch('globaldatafinance.macro_infra.requests_adapter.httpx.AsyncClient')
    async def test_request_headers_override_default_headers(
        self, mock_client_class, tmp_path
    ):
        mock_client = self._mock_stream_client(mock_client_class)
        adapter = RequestsAdapter(
            default_headers={
                'User-Agent': 'configured-client/1.0',
                'Accept': 'application/octet-stream',
            }
        )

        staging = await adapter.async_download_to_staging_file(
            'https://example.com/file.zip',
            str(tmp_path / 'file.zip'),
            headers={'user-agent': 'per-request-client/2.0'},
            max_bytes=16,
        )
        try:
            assert httpx.Headers(
                mock_client.stream.call_args.kwargs['headers']
            ) == httpx.Headers(
                {
                    'Accept': 'application/octet-stream',
                    'User-Agent': 'per-request-client/2.0',
                    'Accept-Encoding': 'identity',
                }
            )
        finally:
            staging.unlink(missing_ok=True)

    @pytest.mark.asyncio
    @patch('globaldatafinance.macro_infra.requests_adapter.httpx.AsyncClient')
    async def test_download_with_custom_timeout(
        self, mock_client_class, tmp_path
    ):
        self._mock_stream_client(mock_client_class)

        staging = await RequestsAdapter().async_download_to_staging_file(
            'https://example.com/file.zip',
            str(tmp_path / 'file.zip'),
            timeout=10.0,
        )
        try:
            mock_client_class.assert_called_once()
            assert mock_client_class.call_args.kwargs['timeout'] == 10.0
        finally:
            staging.unlink(missing_ok=True)


class TestRequestsAdapterDownload:
    @pytest.mark.asyncio
    async def test_valid_chunked_download_stages_bytes_and_keeps_target(
        self, tmp_path, monkeypatch
    ):
        target = tmp_path / 'file.zip'
        target.write_bytes(b'old archive')
        payload = b'new archive contents'
        response = FakeResponse(
            'https://example.com/file.zip',
            [payload[:5], payload[5:]],
            headers={'content-length': str(len(payload))},
        )
        install_fake_http_client(monkeypatch, lambda _url: response)

        staging = await RequestsAdapter().async_download_to_staging_file(
            'https://example.com/file.zip', str(target), chunk_size=5
        )
        try:
            assert staging.read_bytes() == payload
            assert target.read_bytes() == b'old archive'
        finally:
            staging.unlink(missing_ok=True)
        assert _staging_files(target) == []

    @pytest.mark.asyncio
    async def test_content_length_mismatch_raises_and_cleans_staging(
        self, tmp_path, monkeypatch
    ):
        target = tmp_path / 'file.zip'
        target.write_bytes(b'old archive')
        response = FakeResponse(
            'https://example.com/file.zip',
            [b'short'],
            headers={'content-length': '20'},
        )
        install_fake_http_client(monkeypatch, lambda _url: response)

        with pytest.raises(
            httpx.RemoteProtocolError, match='Content-Length mismatch'
        ):
            await RequestsAdapter().async_download_to_staging_file(
                'https://example.com/file.zip', str(target)
            )

        assert target.read_bytes() == b'old archive'
        assert _staging_files(target) == []

    @pytest.mark.asyncio
    async def test_staging_download_does_not_promote_target(
        self, tmp_path, monkeypatch
    ):
        target = tmp_path / 'file.zip'
        old_bytes = b'old archive'
        target.write_bytes(old_bytes)
        payload = b'staged archive contents'
        response = FakeResponse('https://example.com/file.zip', [payload])
        install_fake_http_client(monkeypatch, lambda _url: response)

        staging_path = await RequestsAdapter().async_download_to_staging_file(
            'https://example.com/file.zip', str(target)
        )
        try:
            assert staging_path.parent == tmp_path
            assert staging_path.name.startswith(f'.{target.name}.')
            assert staging_path.suffix == '.part'
            assert staging_path.read_bytes() == payload
            assert target.read_bytes() == old_bytes
        finally:
            staging_path.unlink(missing_ok=True)

        assert _staging_files(target) == []

    @pytest.mark.asyncio
    async def test_response_observer_sees_the_accepted_response_first(
        self, tmp_path, monkeypatch
    ):
        target = tmp_path / 'file.zip'
        response = FakeResponse(
            'https://example.com/file.zip',
            [b'archive'],
            headers={'content-length': '7'},
        )
        install_fake_http_client(monkeypatch, lambda _url: response)
        observed: list[tuple[int, str, bool]] = []

        def observe(accepted: object) -> None:
            assert isinstance(accepted, FakeResponse)
            observed.append(
                (
                    accepted.status_code,
                    accepted.headers['content-length'],
                    accepted.iterated,
                )
            )

        staging_path = await RequestsAdapter().async_download_to_staging_file(
            'https://example.com/file.zip',
            str(target),
            max_bytes=16,
            response_observer=observe,
        )
        try:
            assert observed == [(200, '7', False)]
            assert staging_path.read_bytes() == b'archive'
        finally:
            staging_path.unlink(missing_ok=True)

    @pytest.mark.asyncio
    async def test_response_observer_failure_aborts_and_cleans_staging(
        self, tmp_path, monkeypatch
    ):
        target = tmp_path / 'file.zip'
        response = FakeResponse('https://example.com/file.zip', [b'archive'])
        install_fake_http_client(monkeypatch, lambda _url: response)

        def reject(_accepted: object) -> None:
            raise RuntimeError('observer rejected the response')

        with pytest.raises(RuntimeError, match='observer rejected'):
            await RequestsAdapter().async_download_to_staging_file(
                'https://example.com/file.zip',
                str(target),
                response_observer=reject,
            )

        assert response.iterated is False
        assert _staging_files(target) == []

    @pytest.mark.asyncio
    async def test_rejected_status_never_reaches_the_observer(
        self, tmp_path, monkeypatch
    ):
        target = tmp_path / 'file.zip'
        response = FakeResponse(
            'https://example.com/file.zip', [b'busy'], status_code=503
        )
        install_fake_http_client(monkeypatch, lambda _url: response)
        observer = MagicMock()

        with pytest.raises(httpx.HTTPStatusError):
            await RequestsAdapter().async_download_to_staging_file(
                'https://example.com/file.zip',
                str(target),
                response_observer=observer,
            )

        observer.assert_not_called()
        assert _staging_files(target) == []

    @pytest.mark.asyncio
    async def test_content_length_limit_preserves_old_zip_and_cleans_staging(
        self, tmp_path, monkeypatch
    ):
        target = tmp_path / 'file.zip'
        old_bytes = b'old archive'
        target.write_bytes(old_bytes)
        response = FakeResponse(
            'https://example.com/file.zip',
            [b'new archive'],
            headers={'content-length': '11'},
        )
        install_fake_http_client(monkeypatch, lambda _url: response)

        with pytest.raises(SecurityError, match='Content-Length exceeds'):
            await RequestsAdapter().async_download_to_staging_file(
                'https://example.com/file.zip', str(target), max_bytes=10
            )

        assert target.read_bytes() == old_bytes
        assert response.iterated is False
        assert _staging_files(target) == []

    @pytest.mark.asyncio
    async def test_stream_limit_preserves_old_target_and_cleans_staging(
        self, tmp_path, monkeypatch
    ):
        target = tmp_path / 'file.zip'
        old_bytes = b'old archive'
        target.write_bytes(old_bytes)
        response = FakeResponse(
            'https://example.com/file.zip', [b'abcd', b'efgh']
        )
        install_fake_http_client(monkeypatch, lambda _url: response)

        with pytest.raises(SecurityError, match='download exceeds'):
            await RequestsAdapter().async_download_to_staging_file(
                'https://example.com/file.zip', str(target), max_bytes=6
            )

        assert target.read_bytes() == old_bytes
        assert _staging_files(target) == []

    @pytest.mark.asyncio
    async def test_http_failure_preserves_old_target_and_cleans_staging(
        self, tmp_path, monkeypatch
    ):
        target = tmp_path / 'file.zip'
        old_bytes = b'old archive'
        target.write_bytes(old_bytes)
        response = FakeResponse(
            'https://example.com/file.zip', [], status_code=503
        )
        install_fake_http_client(monkeypatch, lambda _url: response)

        with pytest.raises(httpx.HTTPStatusError):
            await RequestsAdapter().async_download_to_staging_file(
                'https://example.com/file.zip', str(target)
            )

        assert target.read_bytes() == old_bytes
        assert _staging_files(target) == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ('write_error', 'expected_error'),
        [
            ('No space left on device', DiskFullError),
            ('Permission denied', PathPermissionError),
            ('I/O error', FileWriteError),
        ],
    )
    async def test_write_failure_preserves_old_target_and_cleans_staging(
        self, tmp_path, monkeypatch, write_error, expected_error
    ):
        target = tmp_path / 'file.zip'
        old_bytes = b'old archive'
        target.write_bytes(old_bytes)
        response = FakeResponse(
            'https://example.com/file.zip', [b'new archive']
        )
        install_fake_http_client(monkeypatch, lambda _url: response)

        original_open: Callable[..., IO[Any]] = Path.open

        class FailingWriteFile:
            def __init__(self, file_handle: IO[Any]):
                self.file_handle = file_handle

            def __enter__(self) -> FailingWriteFile:
                self.file_handle.__enter__()
                return self

            def __exit__(
                self,
                exc_type: type[BaseException] | None,
                exc: BaseException | None,
                traceback: TracebackType | None,
            ) -> None:
                self.file_handle.__exit__(exc_type, exc, traceback)

            def write(self, _chunk: bytes) -> int:
                raise OSError(write_error)

        def open_with_failure(
            path: Path, *args: object, **kwargs: object
        ) -> IO[Any] | FailingWriteFile:
            file_handle = original_open(path, *args, **kwargs)
            if path.name.startswith(f'.{target.name}.'):
                return FailingWriteFile(file_handle)
            return file_handle

        monkeypatch.setattr(Path, 'open', open_with_failure)

        with pytest.raises(expected_error):
            await RequestsAdapter().async_download_to_staging_file(
                'https://example.com/file.zip', str(target)
            )

        assert target.read_bytes() == old_bytes
        assert _staging_files(target) == []

    @pytest.mark.asyncio
    async def test_cancellation_cleans_staging_and_preserves_old_target(
        self, tmp_path, monkeypatch
    ):
        target = tmp_path / 'file.zip'
        old_bytes = b'old archive'
        target.write_bytes(old_bytes)
        started = asyncio.Event()

        class BlockingResponse(FakeResponse):
            async def aiter_bytes(self, *, chunk_size: int):
                del chunk_size
                yield b'partial new archive'
                started.set()
                await asyncio.Future()

        response = BlockingResponse(
            'https://example.com/file.zip', [b'ignored by override']
        )
        install_fake_http_client(monkeypatch, lambda _url: response)

        task = asyncio.create_task(
            RequestsAdapter().async_download_to_staging_file(
                'https://example.com/file.zip', str(target)
            )
        )
        await asyncio.wait_for(started.wait(), timeout=1.0)
        task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await task

        assert target.read_bytes() == old_bytes
        assert _staging_files(target) == []

    @pytest.mark.asyncio
    async def test_invalid_byte_limit_has_no_filesystem_or_network_side_effect(
        self, tmp_path, monkeypatch
    ):
        target = tmp_path / 'file.zip'
        target.write_bytes(b'old archive')
        called = False

        def response_factory(_url: str) -> FakeResponse:
            nonlocal called
            called = True
            return FakeResponse(_url, [b'never used'])

        install_fake_http_client(monkeypatch, response_factory)

        with pytest.raises(ValueError, match='max_bytes'):
            await RequestsAdapter().async_download_to_staging_file(
                'https://example.com/file.zip', str(target), max_bytes=0
            )

        assert called is False
        assert target.read_bytes() == b'old archive'
        assert _staging_files(target) == []
