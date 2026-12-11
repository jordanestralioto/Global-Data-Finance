"""Canonical Arrow session writer tests for B3 Parquet outputs."""

from __future__ import annotations

from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from globaldatafinance.brazil.b3_data.historical_quotes import (
    CotahistParserB3,
    parquet_writer,
)
from globaldatafinance.brazil.b3_data.historical_quotes.integrity import (
    B3RecordContext,
)
from globaldatafinance.brazil.b3_data.historical_quotes.parquet_writer import (
    session as b3_session,
)
from globaldatafinance.macro_exceptions import ExtractionError
from globaldatafinance.macro_infra.temporary_files import (
    reserve_temporary_path,
)
from tests.support.builders import build_cotahist_record

pytestmark = pytest.mark.integration


def _batches(tickers: list[str], schema: pa.Schema) -> list[pa.RecordBatch]:
    """Convert canonical parser rows into typed B3 Arrow batches."""
    parser = CotahistParserB3()
    rows = []
    for index, ticker in enumerate(tickers, start=1):
        row = parser.parse_line_to_csv_row(
            build_cotahist_record(ticker=ticker),
            {'010'},
            context=B3RecordContext('COTAHIST_A2024.TXT', '', index, index),
            source_year=2024,
            source_sha256='a' * 64,
        )
        assert row is not None
        rows.append(row)
    return parquet_writer.B3ParquetWriterSession._csv_rows_to_batches(
        rows, schema
    )


def test_session_writes_canonical_arrow_schema_and_values(
    tmp_path: Path,
) -> None:
    """Session persistence validates schema, values, and zstd output."""
    output = tmp_path / 'quotes.parquet'
    schema = parquet_writer.build_b3_schema()
    session = parquet_writer.B3ParquetWriterSession().open(output, schema)

    session.write_batches(_batches(['PETR4'], schema))
    session.close()

    parquet = pq.ParquetFile(output)
    assert parquet.schema_arrow == schema
    assert parquet.read()['ticker'].to_pylist() == ['PETR4']
    assert b'pandas' not in (parquet.schema_arrow.metadata or {})
    assert [path.name for path in tmp_path.iterdir()] == ['quotes.parquet']


def test_session_copies_existing_batches_and_appends_new_rows(
    tmp_path: Path,
) -> None:
    """A new session can copy existing canonical batches and add more rows."""
    first = tmp_path / 'first.parquet'
    combined = tmp_path / 'combined.parquet'
    schema = parquet_writer.build_b3_schema()

    initial = parquet_writer.B3ParquetWriterSession().open(first, schema)
    initial.write_batches(_batches(['PETR4'], schema))
    initial.close()

    target = parquet_writer.B3ParquetWriterSession().open(combined, schema)
    with pq.ParquetFile(first) as existing:
        target.write_batches(existing.iter_batches())
    target.write_batches(_batches(['VALE3'], schema))
    target.close()

    assert pq.ParquetFile(combined).read()['ticker'].to_pylist() == [
        'PETR4',
        'VALE3',
    ]


def test_session_rejects_copying_a_noncanonical_parquet_schema(
    tmp_path: Path,
) -> None:
    """Batch writes cannot silently cast an unrelated Parquet contract."""
    wrong = tmp_path / 'wrong.parquet'
    output = tmp_path / 'quotes.parquet'
    pq.write_table(pa.table({'wrong': [1]}), wrong)
    session = parquet_writer.B3ParquetWriterSession().open(
        output, parquet_writer.build_b3_schema()
    )

    try:
        with (
            pq.ParquetFile(wrong) as existing,
            pytest.raises(ExtractionError, match='schema is incompatible'),
        ):
            session.write_batches(existing.iter_batches())
    finally:
        session.close()

    assert pq.ParquetFile(wrong).schema_arrow.names == ['wrong']
    assert pq.ParquetFile(output).metadata.num_rows == 0


def test_temporary_reservation_allocates_distinct_same_directory_paths(
    tmp_path: Path,
) -> None:
    """Concurrent writes cannot share a temporary artifact name."""
    output = tmp_path / 'quotes.parquet'

    first = reserve_temporary_path(output, suffix='.parquet.tmp')
    second = reserve_temporary_path(output, suffix='.parquet.tmp')
    try:
        assert first != second
        assert first.parent == second.parent == tmp_path
        assert first.name.endswith('.parquet.tmp')
        assert second.name.endswith('.parquet.tmp')
    finally:
        first.unlink(missing_ok=True)
        second.unlink(missing_ok=True)


def test_session_splits_large_row_lists_into_bounded_record_batches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CSV bridge output stays bounded by RECORD_BATCH_LIMIT per batch."""
    monkeypatch.setattr(b3_session, 'RECORD_BATCH_LIMIT', 4)
    schema = parquet_writer.build_b3_schema()
    tickers = [f'GD{index:010d}' for index in range(9)]
    batches = _batches(tickers, schema)
    output = tmp_path / 'quotes.parquet'

    session = parquet_writer.B3ParquetWriterSession(row_group_limit=5).open(
        output, schema
    )
    session.write_batches(batches)
    session.close()

    table = pq.read_table(output, columns=['ticker'])
    metadata = pq.ParquetFile(output).metadata
    assert [batch.num_rows for batch in batches] == [4, 4, 1]
    assert session.rows_written == metadata.num_rows == len(tickers)
    assert table['ticker'].to_pylist() == tickers
    assert [
        metadata.row_group(index).num_rows
        for index in range(metadata.num_row_groups)
    ] == [5, 3, 1]
