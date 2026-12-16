"""Public CVM download results classify every failed item by its cause."""

from __future__ import annotations

import asyncio
import errno
import gzip
import io
import zipfile
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path
from typing import Literal

import httpx
import pyarrow.parquet as pq
import pytest

from globaldatafinance import (
    DownloadFailureCVM,
    DownloadResultCVM,
    FailureKind,
    FundamentalStocksDataCVM,
)
from globaldatafinance.brazil.cvm.ingestion import http_retry
from globaldatafinance.core.config import NetworkSettings, Settings
from tests.support.fake_http import install_mock_http_transport
from tests.support.zip_read_faults import FailingZipReads

pytestmark = pytest.mark.integration

ZIP_NAME = 'dfp_cia_aberta_2024.zip'
MEMBER = 'dfp_cia_aberta_BPA_con_2024.csv'
_REAL_SLEEP = asyncio.sleep


def _zip(
    members: dict[str, bytes], compression: int = zipfile.ZIP_DEFLATED
) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', compression) as archive:
        for name, payload in members.items():
            archive.writestr(name, payload)
    return buffer.getvalue()


def _damaged_zip(compression: int = zipfile.ZIP_DEFLATED) -> bytes:
    rows = ''.join(f'{index};text{index}\n' for index in range(5_000))
    raw = bytearray(_zip({MEMBER: f'id;value\n{rows}'.encode()}, compression))
    with zipfile.ZipFile(io.BytesIO(bytes(raw))) as archive:
        info = archive.getinfo(MEMBER)
    start = (
        info.header_offset + 30 + len(info.filename.encode()) + len(info.extra)
    )
    for index in range(start + 2, start + 10):
        raw[index] ^= 0xFF
    return bytes(raw)


def _respond_with(
    body: bytes, *, chunked: bool = False
) -> Callable[[httpx.Request], httpx.Response]:
    async def chunks() -> AsyncIterator[bytes]:
        yield body

    def respond(_request: httpx.Request) -> httpx.Response:
        if chunked:
            return httpx.Response(200, content=chunks())
        return httpx.Response(200, content=body)

    return respond


def _record_waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Record retry waits while finalizer polling keeps the real loop."""
    waits: list[float] = []

    async def recording_sleep(delay: float, result: object = None) -> object:
        if delay > 0.01:
            waits.append(delay)
            delay = 0
        return await _REAL_SLEEP(delay, result)

    monkeypatch.setattr(asyncio, 'sleep', recording_sleep)
    return waits


def _download(destination: Path, *, max_retries: int = 0) -> DownloadResultCVM:
    client = FundamentalStocksDataCVM(
        settings=Settings(network=NetworkSettings(max_retries=max_retries))
    )
    return client.download(
        destination_path=str(destination),
        list_docs=['DFP'],
        initial_year=2024,
        last_year=2024,
        automatic_extractor=True,
    )


def _year_dir(destination: Path) -> Path:
    return destination / 'DFP' / '2024'


@pytest.mark.parametrize('form', ['seconds', 'http-date'])
def test_rate_limit_returns_the_server_wait_without_sleeping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, form: str
) -> None:
    """429 with zero retries is network, carries 120 s, and never sleeps."""
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    header = (
        '120'
        if form == 'seconds'
        else format_datetime(now + timedelta(seconds=120), usegmt=True)
    )
    monkeypatch.setattr(http_retry, 'utc_now', lambda: now)
    install_mock_http_transport(
        monkeypatch,
        lambda _request: httpx.Response(429, headers={'Retry-After': header}),
    )
    waits = _record_waits(monkeypatch)

    result = _download(tmp_path)

    failure = result.failures['DFP_2024']
    assert failure.kind is FailureKind.NETWORK
    assert failure.retry_after_seconds == 120
    assert failure.http_status == 429
    assert result.failed_downloads['DFP_2024'] == failure.message
    assert failure.message.startswith(
        "NetworkError: Network error while downloading 'DFP_2024'. "
        "HTTPStatusError: Client error '429 Too Many Requests'"
    )
    assert waits == []
    assert list(_year_dir(tmp_path).iterdir()) == []


def test_one_retry_waits_at_least_the_requested_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With one retry the library waits Retry-After before trying again."""
    attempts = 0
    payload = _zip({MEMBER: b'id;value\n1;10\n'})

    def respond(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(429, headers={'Retry-After': '120'})
        return httpx.Response(200, content=payload)

    install_mock_http_transport(monkeypatch, respond)
    waits = _record_waits(monkeypatch)

    result = _download(tmp_path, max_retries=1)

    assert result.successful_downloads == ['DFP_2024']
    assert attempts == 2
    assert len(waits) == 1
    assert waits[0] >= 120


def _encoded_error_page(status: int) -> httpx.Response:
    """Mimic a CDN error page compressed despite ``Accept-Encoding``."""
    return httpx.Response(
        status,
        headers={'Retry-After': '120', 'Content-Encoding': 'gzip'},
        content=gzip.compress(b'<html>busy</html>' * 64),
    )


@pytest.mark.parametrize('status', [429, 503])
def test_encoded_error_page_keeps_its_status_and_server_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    """A gzip error body is never read, so it cannot hide Retry-After."""
    install_mock_http_transport(
        monkeypatch, lambda _request: _encoded_error_page(status)
    )
    waits = _record_waits(monkeypatch)

    result = _download(tmp_path)

    failure = result.failures['DFP_2024']
    assert failure.kind is FailureKind.NETWORK
    assert failure.http_status == status
    assert failure.retry_after_seconds == 120
    assert waits == []
    assert list(_year_dir(tmp_path).iterdir()) == []


def test_encoded_rate_limit_is_retried_after_the_server_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An encoded 429 stays retryable instead of becoming a final refusal."""
    attempts = 0
    payload = _zip({MEMBER: b'id;value\n1;10\n'})

    def respond(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return _encoded_error_page(429)
        return httpx.Response(200, content=payload)

    install_mock_http_transport(monkeypatch, respond)
    waits = _record_waits(monkeypatch)

    result = _download(tmp_path, max_retries=1)

    assert result.successful_downloads == ['DFP_2024']
    assert attempts == 2
    assert len(waits) == 1
    assert waits[0] >= 120


@pytest.mark.parametrize('failure_mode', ['503', 'timeout'])
def test_unavailable_or_slow_servers_are_network_without_a_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure_mode: str
) -> None:
    """503 without Retry-After and timeouts leave retry_after_seconds None."""

    def respond(request: httpx.Request) -> httpx.Response:
        if failure_mode == 'timeout':
            raise httpx.ReadTimeout('read timed out', request=request)
        return httpx.Response(503)

    install_mock_http_transport(monkeypatch, respond)

    failure = _download(tmp_path).failures['DFP_2024']

    assert failure.kind is FailureKind.NETWORK
    assert failure.retry_after_seconds is None
    assert failure.http_status == (503 if failure_mode == '503' else None)


@pytest.mark.parametrize('chunked', [False, True])
def test_short_row_is_content_with_its_member_and_keeps_the_zip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, chunked: bool
) -> None:
    """A short CSV row is content even without Content-Length."""
    payload = _zip({MEMBER: b'id;value;note\n1;10;a\n2;20\n'})
    install_mock_http_transport(
        monkeypatch, _respond_with(payload, chunked=chunked)
    )

    result = _download(tmp_path)

    failure = result.failures['DFP_2024']
    assert failure.kind is FailureKind.CONTENT
    assert failure.member == MEMBER
    assert failure.message == (
        f'ExtractionFailed: CSV structure error source={ZIP_NAME}; '
        f'member={MEMBER}; record=2; line=3; expected_fields=3; '
        "observed_fields=2; value='2;20'"
    )
    assert (_year_dir(tmp_path) / ZIP_NAME).read_bytes() == payload
    assert not list(_year_dir(tmp_path).glob('*.parquet'))


def test_extra_fields_stay_content_and_header_only_csv_stays_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Extra fields are content; a header-only CSV still publishes."""
    install_mock_http_transport(
        monkeypatch,
        _respond_with(_zip({MEMBER: b'id;value\n1;2;3\n'})),
    )
    extra = _download(tmp_path / 'extra').failures['DFP_2024']

    install_mock_http_transport(
        monkeypatch, _respond_with(_zip({MEMBER: b'id;value\n'}))
    )
    header_only = _download(tmp_path / 'header')

    assert extra.kind is FailureKind.CONTENT
    assert 'expected_fields=2; observed_fields=3' in extra.message
    assert header_only.successful_downloads == ['DFP_2024']
    parquet = pq.ParquetFile(
        _year_dir(tmp_path / 'header') / 'dfp_cia_aberta_BPA_con_2024.parquet'
    )
    assert parquet.metadata.num_rows == 0
    assert parquet.schema_arrow.names == ['id', 'value']


@pytest.mark.parametrize('stage', ['download', 'parquet'])
def test_full_disk_is_a_local_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    """ENOSPC while staging the ZIP or writing Parquet is always local."""
    install_mock_http_transport(
        monkeypatch, _respond_with(_zip({MEMBER: b'id;value\n1;10\n'}))
    )
    no_space = OSError(errno.ENOSPC, 'No space left on device')
    if stage == 'download':
        original_open = Path.open

        class _NoSpaceFile:
            def __enter__(self) -> _NoSpaceFile:
                return self

            def __exit__(self, *_exception: object) -> None:
                return None

            def write(self, _data: bytes) -> int:
                raise no_space

        def open_on_full_disk(path: Path, mode: str = 'r', *args, **kwargs):
            if path.name.endswith('.part') and 'w' in mode:
                return _NoSpaceFile()
            return original_open(path, mode, *args, **kwargs)

        monkeypatch.setattr(Path, 'open', open_on_full_disk)
    else:

        def fail_write(*_args: object, **_kwargs: object) -> None:
            raise no_space

        monkeypatch.setattr(pq.ParquetWriter, 'write_table', fail_write)

    failure = _download(tmp_path).failures['DFP_2024']

    assert failure.kind is FailureKind.LOCAL
    assert 'DiskFull' in failure.message
    assert not list(_year_dir(tmp_path).glob('*.parquet'))


def test_successful_non_zip_body_is_network_and_never_published(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An HTTP 200 page without the ZIP signature is a network failure."""
    install_mock_http_transport(
        monkeypatch, _respond_with(b'<html>' + b'x' * 291)
    )

    failure = _download(tmp_path).failures['DFP_2024']

    assert failure.kind is FailureKind.NETWORK
    assert 'is not a ZIP archive' in failure.message
    assert list(_year_dir(tmp_path).iterdir()) == []


def test_damaged_complete_zip_is_content_and_kept_as_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A whole archive with damaged member data is content for that member."""
    payload = _damaged_zip()
    install_mock_http_transport(monkeypatch, _respond_with(payload))

    failure = _download(tmp_path).failures['DFP_2024']

    assert failure.kind is FailureKind.CONTENT
    assert failure.member == MEMBER
    assert failure.message.startswith('CorruptedZIP: CRC validation failed: ')
    assert failure.message.endswith(f'; source={ZIP_NAME}; member={MEMBER}')
    assert (_year_dir(tmp_path) / ZIP_NAME).read_bytes() == payload
    assert not list(_year_dir(tmp_path).glob('*.parquet'))


def test_damaged_zip_without_content_length_is_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without proof of a complete transfer an archive defect is network."""
    install_mock_http_transport(
        monkeypatch, _respond_with(_damaged_zip(), chunked=True)
    )

    failure = _download(tmp_path).failures['DFP_2024']

    assert failure.kind is FailureKind.NETWORK
    assert failure.member is None
    assert 'CRC validation failed' in failure.message
    assert list(_year_dir(tmp_path).iterdir()) == []


def _keep_previous_zip(destination: Path) -> bytes:
    """Place a valid archive from an earlier run at the final ZIP name."""
    previous = _zip({MEMBER: b'id;value\n1;previous\n'})
    _year_dir(destination).mkdir(parents=True)
    (_year_dir(destination) / ZIP_NAME).write_bytes(previous)
    return previous


def _directory_only_zip() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        archive.mkdir('reports')
    return buffer.getvalue()


def test_damaged_bzip2_member_is_content_and_kept_as_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BZIP2 reports corrupt data as OSError; it is still a content defect."""
    payload = _damaged_zip(zipfile.ZIP_BZIP2)
    install_mock_http_transport(monkeypatch, _respond_with(payload))

    failure = _download(tmp_path).failures['DFP_2024']

    assert failure.kind is FailureKind.CONTENT
    assert failure.member == MEMBER
    assert failure.message == (
        'CorruptedZIP: CRC validation failed: Invalid data stream; '
        f'source={ZIP_NAME}; member={MEMBER}'
    )
    assert (_year_dir(tmp_path) / ZIP_NAME).read_bytes() == payload


@pytest.mark.parametrize('operation', ['read', 'seek'])
def test_disk_failure_during_inspection_keeps_the_previous_zip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    operation: Literal['read', 'seek'],
) -> None:
    """A failed disk read or seek is local even when zipfile hides it."""
    previous = _keep_previous_zip(tmp_path)
    payload = _zip({MEMBER: b'id;value\n1;new\n'})
    install_mock_http_transport(monkeypatch, _respond_with(payload))
    reads = FailingZipReads(
        monkeypatch,
        OSError(errno.EIO, f'injected {operation} failure'),
        selects=lambda path: path.endswith('.part'),
        below_offset=len(payload),
        operation=operation,
    )

    failure = _download(tmp_path).failures['DFP_2024']

    assert failure.kind is FailureKind.LOCAL
    assert failure.message == str(reads.error)
    assert reads.failed_offsets
    assert [path.name for path in _year_dir(tmp_path).iterdir()] == [ZIP_NAME]
    assert (_year_dir(tmp_path) / ZIP_NAME).read_bytes() == previous


@pytest.mark.parametrize(
    'payload',
    [_zip({'readme.txt': b'hello'}), _directory_only_zip()],
    ids=['text-member-only', 'directory-only'],
)
def test_zip_without_csv_and_content_length_keeps_the_previous_zip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, payload: bytes
) -> None:
    """A missing CSV is a ZIP defect, so it also needs proof of transfer."""
    previous = _keep_previous_zip(tmp_path)
    install_mock_http_transport(
        monkeypatch, _respond_with(payload, chunked=True)
    )

    failure = _download(tmp_path).failures['DFP_2024']

    assert failure.kind is FailureKind.NETWORK
    assert failure.message.endswith(': ZIP archive has no CSV member')
    assert [path.name for path in _year_dir(tmp_path).iterdir()] == [ZIP_NAME]
    assert (_year_dir(tmp_path) / ZIP_NAME).read_bytes() == previous


@pytest.mark.parametrize(
    'payload',
    [_zip({'readme.txt': b'hello'}), _directory_only_zip()],
    ids=['text-member-only', 'directory-only'],
)
def test_complete_zip_without_csv_is_content_and_kept_as_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, payload: bytes
) -> None:
    """With HTTP 200 and Content-Length, a ZIP without CSV is content."""
    _keep_previous_zip(tmp_path)
    install_mock_http_transport(monkeypatch, _respond_with(payload))

    failure = _download(tmp_path).failures['DFP_2024']

    assert failure.kind is FailureKind.CONTENT
    assert failure.message == (
        f'CorruptedZIP: ZIP archive has no CSV member; source={ZIP_NAME}'
    )
    assert (_year_dir(tmp_path) / ZIP_NAME).read_bytes() == payload


@pytest.mark.parametrize(
    'declare',
    [
        lambda size: f'+{size}',
        lambda size: f'{size // 10}_{size % 10}',
    ],
    ids=['signed', 'digit-separator'],
)
def test_non_decimal_content_length_never_proves_a_complete_transfer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    declare: Callable[[int], str],
) -> None:
    """Only ASCII digits declare a length, so a damaged ZIP stays network."""
    previous = _keep_previous_zip(tmp_path)
    payload = _damaged_zip()
    install_mock_http_transport(
        monkeypatch,
        lambda _request: httpx.Response(
            200,
            headers={'Content-Length': declare(len(payload))},
            content=payload,
        ),
    )

    failure = _download(tmp_path).failures['DFP_2024']

    assert failure.kind is FailureKind.NETWORK
    assert failure.member is None
    assert [path.name for path in _year_dir(tmp_path).iterdir()] == [ZIP_NAME]
    assert (_year_dir(tmp_path) / ZIP_NAME).read_bytes() == previous


def test_zero_padded_wait_above_the_limit_stops_retrying(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Leading zeros never hide a server wait above the retry limit."""
    attempts = 0

    def respond(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(
            429, headers={'Retry-After': '00000000000000000360'}
        )

    install_mock_http_transport(monkeypatch, respond)
    waits = _record_waits(monkeypatch)

    failure = _download(tmp_path, max_retries=1).failures['DFP_2024']

    assert failure.kind is FailureKind.NETWORK
    assert failure.retry_after_seconds == 360
    assert attempts == 1
    assert waits == []


def test_retry_after_date_outside_the_http_forms_is_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A date in an unknown zone neither blocks nor stretches the retry."""
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    monkeypatch.setattr(http_retry, 'utc_now', lambda: now)
    attempts = 0
    payload = _zip({MEMBER: b'id;value\n1;10\n'})

    def respond(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(
                429, headers={'Retry-After': 'Mon, 01 Jun 2026 12:10:00 XYZ'}
            )
        return httpx.Response(200, content=payload)

    install_mock_http_transport(monkeypatch, respond)
    waits = _record_waits(monkeypatch)

    result = _download(tmp_path, max_retries=1)

    assert result.successful_downloads == ['DFP_2024']
    assert attempts == 2
    assert len(waits) == 1
    assert waits[0] < 600


def test_unsafe_member_name_is_content_without_exposing_the_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unsafe member name is an archive defect with no member field."""
    payload = _zip({'../evil.csv': b'a;b\n1;2\n'})
    install_mock_http_transport(monkeypatch, _respond_with(payload))

    failure = _download(tmp_path).failures['DFP_2024']

    assert failure.kind is FailureKind.CONTENT
    assert failure.member is None
    assert failure.message == (
        "CorruptedZIP: unsafe ZIP member path: '../evil.csv'; "
        f'source={ZIP_NAME}'
    )
    assert (_year_dir(tmp_path) / ZIP_NAME).read_bytes() == payload


def test_content_messages_repeat_exactly_for_the_same_defect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Content text has no path, staging name, digest, time, or attempt."""
    payload = _zip({MEMBER: b'id;value\n1;10\n2\n'})
    install_mock_http_transport(monkeypatch, _respond_with(payload))

    first = _download(tmp_path / 'first' / 'nested').failures['DFP_2024']
    second = _download(tmp_path / 'second').failures['DFP_2024']

    assert first == second
    assert str(tmp_path) not in first.message
    assert '.part' not in first.message
    assert first.message.count(ZIP_NAME) == 1


def test_one_defective_year_never_hides_another_year(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A content failure is recorded while the next year still publishes."""
    good = _zip({'dfp_cia_aberta_BPA_con_2023.csv': b'id;value\n1;10\n'})
    bad = _damaged_zip()

    def respond(request: httpx.Request) -> httpx.Response:
        body = good if request.url.path.endswith('2023.zip') else bad
        return httpx.Response(200, content=body)

    install_mock_http_transport(monkeypatch, respond)
    client = FundamentalStocksDataCVM(
        settings=Settings(network=NetworkSettings(max_retries=0))
    )

    result = client.download(
        destination_path=str(tmp_path),
        list_docs=['DFP'],
        initial_year=2023,
        last_year=2024,
        automatic_extractor=True,
    )

    assert result.successful_downloads == ['DFP_2023']
    assert result.failures['DFP_2024'].kind is FailureKind.CONTENT
    assert set(result.failed_downloads) == set(result.failures) == {'DFP_2024'}


def test_environment_can_disable_library_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DATAFINANCE_NETWORK_MAX_RETRIES=0 performs exactly one attempt."""
    attempts = 0

    def respond(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(503, headers={'Retry-After': '30'})

    monkeypatch.setenv('DATAFINANCE_NETWORK_MAX_RETRIES', '0')
    install_mock_http_transport(monkeypatch, respond)

    result = FundamentalStocksDataCVM().download(
        destination_path=str(tmp_path),
        list_docs=['DFP'],
        initial_year=2024,
        last_year=2024,
        automatic_extractor=True,
    )

    assert attempts == 1
    assert result.failures['DFP_2024'].retry_after_seconds == 30


def test_public_failure_types_build_results_without_network() -> None:
    """Consumers can build classified results directly in their tests."""
    failure = DownloadFailureCVM(
        kind=FailureKind.CONTENT, message='defect', member=MEMBER
    )

    result = DownloadResultCVM(failures={'DFP_2024': failure})

    assert result.failed_downloads == {'DFP_2024': 'defect'}
    assert result.failures['DFP_2024'] is failure
    assert FailureKind('network') is FailureKind.NETWORK
