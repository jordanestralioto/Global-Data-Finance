"""B3 writer session, merge, and facade resources close before rollback."""

from __future__ import annotations

import errno
import io
import logging
import os
from collections.abc import Buffer
from pathlib import Path

import psutil
import pyarrow as pa
import pyarrow.fs as pafs
import pyarrow.parquet as pq
import pytest

from globaldatafinance import HistoricalQuotesB3
from globaldatafinance.brazil.b3_data.historical_quotes import (
    CotahistParserB3,
    extraction_service,
)
from globaldatafinance.brazil.b3_data.historical_quotes.integrity import (
    B3RecordContext,
)
from globaldatafinance.brazil.b3_data.historical_quotes.parquet_writer import (
    B3ParquetWriterSession,
    build_b3_schema,
)
from globaldatafinance.macro_exceptions import ExtractionError
from globaldatafinance.macro_infra.transactional_publication.locking import (
    WINDOWS_GUARD_NAME,
)
from tests.support.builders import (
    build_cotahist_record,
    write_cotahist_txt,
)
from tests.support.cleanup_faults import BlockedUnlink

pytestmark = pytest.mark.integration


class _ArmedFile(io.FileIO):
    """A real local file whose writes fail as if the disk became full."""

    def __init__(self, path: str) -> None:
        super().__init__(path, 'wb')
        self.armed = False

    def write(self, data: Buffer, /) -> int:
        if self.armed:
            raise OSError(errno.ENOSPC, 'No space left on device')
        return super().write(data)


class _ArmedFileSystem(pafs.FileSystemHandler):
    """Open Arrow output streams over real files that tests can fill."""

    def __init__(self) -> None:
        self.files: list[_ArmedFile] = []

    def get_type_name(self) -> str:
        return 'armed-local'

    def normalize_path(self, path: str) -> str:
        return path

    def open_output_stream(self, path: str, _metadata: object) -> object:
        self.files.append(_ArmedFile(path))
        return pa.PythonFile(self.files[-1], mode='w')

    def _unsupported(self, *_args: object) -> None:
        raise NotImplementedError

    copy_file = create_dir = delete_dir = delete_dir_contents = _unsupported
    delete_file = delete_root_dir_contents = move = _unsupported
    get_file_info = get_file_info_selector = open_append_stream = _unsupported
    open_input_file = open_input_stream = _unsupported


@pytest.fixture
def armed_streams(monkeypatch: pytest.MonkeyPatch) -> _ArmedFileSystem:
    """Route every B3 Arrow writer through real files that can fill up."""
    handler = _ArmedFileSystem()
    filesystem = pafs.PyFileSystem(handler)
    original_writer = pq.ParquetWriter

    def armed_writer(where, schema, **kwargs):
        return original_writer(
            str(where), schema, filesystem=filesystem, **kwargs
        )

    monkeypatch.setattr(pq, 'ParquetWriter', armed_writer)
    return handler


def _fill_disk_after_row_groups(
    monkeypatch: pytest.MonkeyPatch, streams: _ArmedFileSystem
) -> None:
    """Let row groups reach the file, then fail the Parquet footer write."""
    original_flush = B3ParquetWriterSession.flush_row_group

    def flush_then_fill(self):
        original_flush(self)
        for stream in streams.files:
            stream.armed = True

    monkeypatch.setattr(
        B3ParquetWriterSession, 'flush_row_group', flush_then_fill
    )


@pytest.fixture
def arrow_handles(monkeypatch: pytest.MonkeyPatch) -> tuple[list, list]:
    """Retain real handles so collection cannot conceal missing closes."""
    writers: list = []
    readers: list = []
    original_open = B3ParquetWriterSession.open
    original_reader = pq.ParquetFile

    def observe_open(self, *args, **kwargs):
        session = original_open(self, *args, **kwargs)
        writers.append((session, session._writer))
        return session

    def observe_reader(*args, **kwargs):
        reader = original_reader(*args, **kwargs)
        readers.append(reader)
        return reader

    monkeypatch.setattr(B3ParquetWriterSession, 'open', observe_open)
    monkeypatch.setattr(pq, 'ParquetFile', observe_reader)
    return writers, readers


def _one_batch(
    schema: pa.Schema, *, ticker: str = 'PETR4'
) -> list[pa.RecordBatch]:
    """Build one canonical B3 record batch for session lifecycle tests."""
    row = CotahistParserB3().parse_line_to_csv_row(
        build_cotahist_record(ticker=ticker),
        {'010'},
        context=B3RecordContext('COTAHIST_A2024.TXT', '', 2, 1),
        source_year=2024,
        source_sha256='a' * 64,
    )
    assert row is not None
    return B3ParquetWriterSession._csv_rows_to_batches([row], schema)


def test_source_output_closes_session_before_propagating_write_failure(
    tmp_path: Path, arrow_handles: tuple[list, list]
) -> None:
    """A rejected batch closes the active writer handle immediately."""
    schema = build_b3_schema()
    temp_path = tmp_path / 'source.parquet'
    source_output = extraction_service.zip_processor.writer.SourceOutput(
        temp_path, schema
    )
    source_output.write(_one_batch(schema))
    invalid = pa.record_batch({'wrong': [1]})

    with pytest.raises(ExtractionError, match='schema is incompatible'):
        source_output.write([invalid])

    writers, readers = arrow_handles
    assert len(writers) == 1
    assert source_output.session is not None
    assert source_output.session is writers[0][0]
    assert source_output.digest.rows == 1
    assert source_output.fingerprint != ''
    assert source_output.session.state == 'CLOSED'
    assert writers[0][1].is_open is False
    assert readers
    assert all(reader.closed for reader in readers)
    assert temp_path.is_file()


def test_source_output_empty_write_never_opens_a_writer_session(
    tmp_path: Path, arrow_handles: tuple[list, list]
) -> None:
    """Zero selected rows leave no session open and no artifact on disk."""
    temp_path = tmp_path / 'empty.parquet'
    source_output = extraction_service.zip_processor.writer.SourceOutput(
        temp_path, build_b3_schema()
    )

    source_output.write([])

    writers, readers = arrow_handles
    assert source_output.session is None
    assert source_output.fingerprint == ''
    assert source_output.digest.rows == 0
    assert writers == []
    assert readers == []
    assert not temp_path.exists()


def test_source_output_primary_error_survives_cleanup_flush_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    arrow_handles: tuple[list, list],
) -> None:
    """Cleanup flush error during abort cannot mask the primary write error."""
    schema = build_b3_schema()
    source_output = extraction_service.zip_processor.writer.SourceOutput(
        tmp_path / 'source.parquet', schema
    )
    source_output.write(_one_batch(schema))
    failure = OSError(errno.EIO, 'injected cleanup flush failure')

    def fail_flush(_self):
        raise failure

    monkeypatch.setattr(B3ParquetWriterSession, 'flush_row_group', fail_flush)
    invalid = pa.record_batch({'wrong': [1]})

    with pytest.raises(ExtractionError, match='schema is incompatible'):
        source_output.write([invalid])

    writers, _readers = arrow_handles
    assert len(writers) == 1
    assert source_output.session is not None
    assert source_output.session is writers[0][0]
    assert source_output.digest.rows == 1
    assert source_output.session.state == 'CLOSED'
    assert writers[0][1].is_open is False
    assert source_output.session._pending_batches == []
    assert source_output.session._pending_rows == 0


def test_facade_success_closes_all_handles_before_atomic_publication(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    arrow_handles: tuple[list, list],
) -> None:
    """Atomic replacement runs only after every writer and reader is closed."""
    source = write_cotahist_txt(
        tmp_path, year=2024, records=[build_cotahist_record(ticker='PETR4')]
    )
    output = tmp_path / 'quotes.parquet'
    writers, readers = arrow_handles
    original_replace = os.replace
    publication_states: list[tuple[bool, bool]] = []

    def observe_replace(src, dst):
        if Path(dst) == output:
            publication_states.append(
                (
                    all(not handle.is_open for _session, handle in writers),
                    all(reader.closed for reader in readers),
                )
            )
        return original_replace(src, dst)

    monkeypatch.setattr(os, 'replace', observe_replace)

    result = HistoricalQuotesB3().extract(
        path_of_docs=str(tmp_path),
        initial_year=2024,
        last_year=2024,
        output_filename=output.name,
        processing_mode='slow',
        verbose=False,
    )

    assert result['success'] is True
    assert writers
    assert all(session.state == 'CLOSED' for session, _ in writers)
    assert readers
    assert all(reader.closed for reader in readers)
    assert publication_states == [(True, True)]
    assert pq.read_table(output)['ticker'].to_pylist() == ['PETR4']
    expected = {source, output}
    if os.name == 'nt':
        expected.add(tmp_path / WINDOWS_GUARD_NAME)
    assert set(tmp_path.iterdir()) == expected


def test_merge_schema_failure_closes_existing_reader_and_writer(
    tmp_path: Path, arrow_handles: tuple[list, list]
) -> None:
    """Merge schema rejection closes input readers and discards the output."""
    invalid = tmp_path / 'invalid.parquet'
    output = tmp_path / 'merged.parquet'
    pq.write_table(pa.table({'wrong': [1]}), invalid)
    before = invalid.read_bytes()

    with pytest.raises(ExtractionError, match='schema is incompatible'):
        extraction_service.merge_temp_files_streaming(
            [invalid], output, build_b3_schema()
        )

    writers, readers = arrow_handles
    assert len(writers) == 1
    assert writers[0][0].state == 'CLOSED'
    assert writers[0][1].is_open is False
    assert readers
    assert all(reader.closed for reader in readers)
    assert invalid.read_bytes() == before
    assert not output.exists()
    assert list(tmp_path.iterdir()) == [invalid]


def test_merge_success_closes_every_source_reader_and_output_writer(
    tmp_path: Path, arrow_handles: tuple[list, list]
) -> None:
    """Streaming merge releases all input readers and its output writer."""
    schema = build_b3_schema()
    first = tmp_path / 'first.parquet'
    second = tmp_path / 'second.parquet'
    output = tmp_path / 'merged.parquet'
    for path, ticker in ((first, 'PETR4'), (second, 'VALE3')):
        session = B3ParquetWriterSession().open(path, schema)
        session.write_batches(_one_batch(schema, ticker=ticker))
        session.close()

    rows = extraction_service.merge_temp_files_streaming(
        [first, second], output, schema, expected_rows=[1, 1]
    )

    writers, readers = arrow_handles
    assert rows == 2
    assert len(writers) == 3
    assert all(session.state == 'CLOSED' for session, _ in writers)
    assert all(not handle.is_open for _, handle in writers)
    assert len(readers) >= 5
    assert all(reader.closed for reader in readers)
    assert pq.read_table(output)['ticker'].to_pylist() == ['PETR4', 'VALE3']


def test_source_output_footer_enospc_closes_stream_and_preserves_cause(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    armed_streams: _ArmedFileSystem,
) -> None:
    """Disk full during final close frees the underlying file handle."""
    schema = build_b3_schema()
    temp_path = tmp_path / 'source.parquet'
    _fill_disk_after_row_groups(monkeypatch, armed_streams)
    source_output = extraction_service.zip_processor.writer.SourceOutput(
        temp_path, schema
    )
    source_output.write(_one_batch(schema))
    assert source_output.session is not None

    with pytest.raises(OSError, match='No space left on device') as raised:
        source_output.session.close()

    assert raised.value.errno == errno.ENOSPC
    assert source_output.session.state == 'CLOSED'
    assert source_output.session._writer is None
    assert source_output.session._pending_batches == []
    assert [stream.closed for stream in armed_streams.files] == [True]


@pytest.mark.parametrize(
    ('error_number', 'message'),
    [
        (errno.EACCES, 'injected replace failure'),
        (errno.ENOSPC, 'injected disk full failure'),
        (errno.EIO, 'No space left on device'),
    ],
    ids=['io', 'disk-full-errno', 'disk-full-message'],
)
def test_facade_publication_failure_closes_all_handles_and_keeps_old_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    arrow_handles: tuple[list, list],
    error_number: int,
    message: str,
) -> None:
    """A failed atomic replace preserves previous bytes and closes handles."""
    source = write_cotahist_txt(
        tmp_path, year=2024, records=[build_cotahist_record()]
    )
    output = tmp_path / 'quotes.parquet'
    output.write_bytes(b'previous output')
    original_replace = os.replace
    failure = OSError(error_number, message)

    def fail_replace(src, dst):
        if Path(dst) == output:
            raise failure
        return original_replace(src, dst)

    monkeypatch.setattr(os, 'replace', fail_replace)

    result = HistoricalQuotesB3().extract(
        path_of_docs=str(tmp_path),
        initial_year=2024,
        last_year=2024,
        output_filename=output.name,
        processing_mode='slow',
        verbose=False,
    )

    writers, readers = arrow_handles
    assert result['success'] is False
    assert any(message in error for error in result['errors'].values())
    assert writers
    assert all(session.state == 'CLOSED' for session, _ in writers)
    assert all(not handle.is_open for _, handle in writers)
    assert readers
    assert all(reader.closed for reader in readers)
    assert output.read_bytes() == b'previous output'
    assert source.is_file()


def test_facade_invalid_source_closes_handles_and_preserves_old_output(
    tmp_path: Path,
    arrow_handles: tuple[list, list],
) -> None:
    """A preflight rejection leaves no open handle or transaction file."""
    malformed = build_cotahist_record()[:244]
    source = write_cotahist_txt(tmp_path, year=2024, records=[malformed])
    output = tmp_path / 'quotes.parquet'
    output.write_bytes(b'previous output')

    result = HistoricalQuotesB3().extract(
        path_of_docs=str(tmp_path),
        initial_year=2024,
        last_year=2024,
        output_filename=output.name,
        processing_mode='slow',
        verbose=False,
    )

    writers, readers = arrow_handles
    assert result['success'] is False
    assert result['output_file'] == ''
    assert all(session.state == 'CLOSED' for session, _ in writers)
    assert all(not handle.is_open for _, handle in writers)
    assert all(reader.closed for reader in readers)
    assert output.read_bytes() == b'previous output'
    assert source.is_file()
    assert set(tmp_path.iterdir()) == {source, output}


@pytest.mark.parametrize('failure', ['none', 'rows', 'schema'])
def test_session_validation_always_closes_its_parquet_reader(
    tmp_path: Path, arrow_handles: tuple[list, list], failure: str
) -> None:
    """Both valid and rejected readback artifacts release the real reader."""
    output = tmp_path / 'quotes.parquet'
    session = B3ParquetWriterSession().open(output, build_b3_schema())
    session.close()
    if failure == 'rows':
        session.rows_written = 1
    elif failure == 'schema':
        session.schema = pa.schema([('wrong', pa.int64())])

    if failure == 'none':
        session.validate()
    else:
        with pytest.raises(ExtractionError, match='validation failed'):
            session.validate()

    _writers, readers = arrow_handles
    assert len(readers) == 2
    assert all(reader.closed for reader in readers)


def _record_held_at_unlink(
    monkeypatch: pytest.MonkeyPatch, path: Path
) -> list[bool]:
    """Record whether this process still holds ``path`` when unlinking it."""
    held: list[bool] = []
    unlink = Path.unlink

    def observe(candidate: Path, missing_ok: bool = False) -> None:
        if candidate == path:
            target = os.path.normcase(os.path.realpath(path))
            held.append(
                any(
                    os.path.normcase(os.path.realpath(entry.path)) == target
                    for entry in psutil.Process().open_files()
                )
            )
        unlink(candidate, missing_ok=missing_ok)

    monkeypatch.setattr(Path, 'unlink', observe)
    return held


@pytest.mark.parametrize(
    'blocked', [False, True], ids=['removable', 'blocked']
)
def test_session_open_failure_discards_its_file_or_logs_the_cleanup_cause(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    blocked: bool,
) -> None:
    """A failed open closes its new file, then removes it or logs why not."""
    path = tmp_path / 'quotes.parquet'
    removal = BlockedUnlink(monkeypatch, *([path] if blocked else []))
    held_at_unlink = _record_held_at_unlink(monkeypatch, path)
    unsupported = pa.schema([('interval', pa.month_day_nano_interval())])
    session = B3ParquetWriterSession()

    with (
        caplog.at_level(logging.WARNING, logger='globaldatafinance'),
        pytest.raises(pa.ArrowNotImplementedError, match='month_day_nano'),
    ):
        session.open(path, unsupported)

    failures = int(blocked)
    assert session.state == 'NEW'
    assert session.path is None
    assert held_at_unlink == [False]
    assert removal.attempts == [path] * failures
    assert (
        removal.cleanup_warnings(caplog.records, path)
        == [(logging.WARNING, removal.failure)] * failures
    )
    assert [entry.name for entry in tmp_path.iterdir()] == [
        path.name
    ] * failures


@pytest.mark.parametrize('failure', ['footer', 'row-group'])
def test_session_full_disk_on_close_keeps_cause_and_releases_stream(
    tmp_path: Path, armed_streams: _ArmedFileSystem, failure: str
) -> None:
    """A failed footer or final row group still frees the output file."""
    schema = build_b3_schema()
    session = B3ParquetWriterSession().open(
        tmp_path / 'quotes.parquet', schema
    )
    session.write_batches(_one_batch(schema))
    if failure == 'footer':
        session.flush_row_group()
    armed_streams.files[0].armed = True

    with pytest.raises(OSError, match='No space left on device') as raised:
        session.close()

    assert raised.value.errno == errno.ENOSPC
    assert session.state == 'CLOSED'
    assert [stream.closed for stream in armed_streams.files] == [True]
    session.close()
    assert session.state == 'CLOSED'


@pytest.mark.parametrize('processing_mode', ['fast', 'slow'])
def test_facade_footer_failure_reports_error_and_releases_streams(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    armed_streams: _ArmedFileSystem,
    processing_mode: str,
) -> None:
    """Extraction fails publicly without leaving a writer stream open."""
    output = tmp_path / 'quotes.parquet'
    output.write_bytes(b'previous output')
    source = write_cotahist_txt(
        tmp_path, year=2024, records=[build_cotahist_record()]
    )
    source_before = source.read_bytes()
    _fill_disk_after_row_groups(monkeypatch, armed_streams)

    result = HistoricalQuotesB3().extract(
        path_of_docs=str(tmp_path),
        initial_year=2024,
        last_year=2024,
        output_filename=output.name,
        processing_mode=processing_mode,
        verbose=False,
    )

    assert result['success'] is False
    assert any(
        'No space left on device' in error
        for error in result['errors'].values()
    )
    assert armed_streams.files
    assert all(stream.closed for stream in armed_streams.files)
    assert output.read_bytes() == b'previous output'
    assert source.read_bytes() == source_before
    expected = {source, output}
    if os.name == 'nt':
        expected.add(tmp_path / WINDOWS_GUARD_NAME)
    assert set(tmp_path.iterdir()) == expected
