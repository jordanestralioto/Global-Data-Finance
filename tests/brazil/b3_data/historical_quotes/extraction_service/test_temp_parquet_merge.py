"""Ordered, non-destructive merge tests for B3 transaction artifacts."""

import logging
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from globaldatafinance.brazil.b3_data.historical_quotes import (
    CotahistParserB3,
    extraction_service,
    parquet_writer,
)
from globaldatafinance.brazil.b3_data.historical_quotes.integrity import (
    B3RecordContext,
)
from globaldatafinance.macro_exceptions import ExtractionError
from tests.support.builders import build_cotahist_record
from tests.support.cleanup_faults import BlockedUnlink

pytestmark = pytest.mark.integration


def _write(path: Path, ticker: str) -> None:
    """Create one source temporary artifact through its persistent session."""
    schema = parquet_writer.build_b3_schema()
    row = CotahistParserB3().parse_line_to_csv_row(
        build_cotahist_record(ticker=ticker),
        {'010'},
        context=B3RecordContext('COTAHIST_A2024.TXT', '', 2, 1),
        source_year=2024,
        source_sha256='a' * 64,
    )
    assert row is not None
    batches = parquet_writer.B3ParquetWriterSession._csv_rows_to_batches(
        [row], schema
    )
    session = parquet_writer.B3ParquetWriterSession().open(path, schema)
    session.write_batches(batches)
    session.close()


def test_merge_preserves_source_order_and_temporary_inputs(
    tmp_path: Path,
) -> None:
    """A merge copies batches in caller order and cleans up only at commit."""
    first = tmp_path / 'first.parquet'
    second = tmp_path / 'second.parquet'
    output = tmp_path / 'merged.parquet'
    _write(first, 'PETR4')
    _write(second, 'VALE3')

    rows = extraction_service.merge_temp_files_streaming(
        [first, second], output, parquet_writer.build_b3_schema()
    )

    assert rows == 2
    assert first.exists()
    assert second.exists()
    assert pq.ParquetFile(output).read()['ticker'].to_pylist() == [
        'PETR4',
        'VALE3',
    ]


def test_merge_writes_a_valid_empty_schema_when_no_source_has_matches(
    tmp_path: Path,
) -> None:
    """An all-filtered request still produces a valid empty B3 Parquet."""
    output = tmp_path / 'empty.parquet'
    schema = parquet_writer.build_b3_schema()

    rows = extraction_service.merge_temp_files_streaming([], output, schema)

    parquet = pq.ParquetFile(output)
    assert rows == parquet.metadata.num_rows == 0
    assert parquet.schema_arrow == schema


def test_merge_rejects_schema_mismatch_without_deleting_source_artifacts(
    tmp_path: Path,
) -> None:
    """Invalid temporary schema cannot be promoted or destroy diagnostics."""
    invalid = tmp_path / 'invalid.parquet'
    pq.write_table(pa.table({'wrong': [1]}), invalid)
    output = tmp_path / 'merged.parquet'

    with pytest.raises(ExtractionError, match='schema is incompatible'):
        extraction_service.merge_temp_files_streaming(
            [invalid], output, parquet_writer.build_b3_schema()
        )

    assert invalid.exists()
    assert output.exists() is False


def test_merge_rejects_a_temporary_row_count_mismatch(
    tmp_path: Path,
) -> None:
    """A valid schema is insufficient when source row metrics disagree."""
    source = tmp_path / 'source.parquet'
    output = tmp_path / 'merged.parquet'
    _write(source, 'PETR4')

    with pytest.raises(ExtractionError, match='row count is incompatible'):
        extraction_service.merge_temp_files_streaming(
            [source],
            output,
            parquet_writer.build_b3_schema(),
            expected_rows=[2],
        )

    assert source.exists()
    assert output.exists() is False


def test_merge_rejects_footer_mutation_after_private_validation(
    tmp_path: Path,
) -> None:
    """Reopening a temporary must detect metadata the merge would replace."""
    source = tmp_path / 'source.parquet'
    output = tmp_path / 'merged.parquet'
    _write(source, 'PETR4')
    table = pq.read_table(source)
    metadata = dict(table.schema.metadata or {})
    metadata[b'UNEXPECTED_METADATA'] = b'changed'
    pq.write_table(table.replace_schema_metadata(metadata), source)

    with pytest.raises(ExtractionError, match='metadata differs'):
        extraction_service.merge_temp_files_streaming(
            [source],
            output,
            parquet_writer.build_b3_schema(),
            expected_rows=[1],
        )

    assert source.exists()
    assert not output.exists()


@pytest.mark.parametrize('row_delta', [-1, 1])
@pytest.mark.parametrize('provided_counts', [False, True])
def test_merge_rejects_consumed_rows_that_disagree_with_the_footer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    row_delta: int,
    provided_counts: bool,
) -> None:
    """A source supplies every declared row even below the flush limit."""
    source = tmp_path / 'source.parquet'
    output = tmp_path / 'merged.parquet'
    _write(source, 'PETR4')
    merge = extraction_service.temp_parquet_merge
    read_batches = merge._cancellable_batches

    def change_count(parquet):
        for batch in read_batches(parquet):
            if row_delta < 0:
                yield batch.slice(0, 0)
            else:
                yield batch
                yield batch

    monkeypatch.setattr(merge, '_cancellable_batches', change_count)
    with pytest.raises(ExtractionError, match='consumed row count'):
        merge.merge_temp_files_streaming(
            [source],
            output,
            parquet_writer.build_b3_schema(),
            expected_rows=[1] if provided_counts else None,
        )

    assert source.is_file()
    assert not output.exists()


def test_merge_cleanup_failure_is_logged_without_replacing_the_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A blocked removal of a failed merge keeps the schema diagnostic."""
    valid = tmp_path / 'valid.parquet'
    invalid = tmp_path / 'invalid.parquet'
    output = tmp_path / 'merged.parquet'
    _write(valid, 'PETR4')
    pq.write_table(pa.table({'wrong': [1]}), invalid)
    blocked = BlockedUnlink(monkeypatch, output)

    with (
        caplog.at_level(logging.WARNING, logger='globaldatafinance'),
        pytest.raises(ExtractionError, match='schema is incompatible'),
    ):
        extraction_service.merge_temp_files_streaming(
            [valid, invalid], output, parquet_writer.build_b3_schema()
        )

    assert blocked.attempts == [output]
    assert blocked.cleanup_warnings(caplog.records, output) == [
        (logging.WARNING, blocked.failure)
    ]
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        'invalid.parquet',
        'merged.parquet',
        'valid.parquet',
    ]
