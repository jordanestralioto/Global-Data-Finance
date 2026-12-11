"""Regression tests for bounded source output ownership."""

from pathlib import Path

import pytest

from globaldatafinance.brazil.b3_data.historical_quotes import (
    CotahistParserB3,
    parquet_writer,
)
from globaldatafinance.brazil.b3_data.historical_quotes.integrity import (
    B3RecordContext,
)
from tests.support.builders import build_cotahist_record

pytestmark = pytest.mark.integration


def test_session_flushes_bounded_batches_and_releases_pending_state(
    tmp_path: Path,
) -> None:
    """The writer flushes bounded groups and clears pending Arrow batches."""
    schema = parquet_writer.build_b3_schema()
    parser = CotahistParserB3()
    rows = []
    for index in range(1, 4):
        row = parser.parse_line_to_csv_row(
            build_cotahist_record(),
            {'010'},
            context=B3RecordContext('COTAHIST_A2024.TXT', '', index, index),
            source_year=2024,
            source_sha256='a' * 64,
        )
        assert row is not None
        rows.append(row)
    batches = parquet_writer.B3ParquetWriterSession._csv_rows_to_batches(
        rows, schema
    )
    session = parquet_writer.B3ParquetWriterSession(row_group_limit=2).open(
        tmp_path / 'quotes.parquet', schema
    )

    session.write_batches(batches)
    session.close()

    assert session._pending_batches == []
    assert session._pending_rows == 0
    assert session.rows_written == 3
