"""B3 writer session orchestration and error-boundary tests."""

from __future__ import annotations

from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from globaldatafinance.brazil.b3_data.historical_quotes import (
    parquet_writer,
)

pytestmark = pytest.mark.integration


def test_session_publishes_an_empty_canonical_b3_output(
    tmp_path: Path,
) -> None:
    """An all-filtered extraction still writes a valid empty B3 schema."""
    output = tmp_path / 'empty.parquet'
    schema = parquet_writer.build_b3_schema()

    session = parquet_writer.B3ParquetWriterSession().open(output, schema)
    session.flush_row_group()
    session.close()

    parquet = pq.ParquetFile(output)
    assert parquet.metadata.num_rows == 0
    assert parquet.schema_arrow == schema


@pytest.mark.parametrize('row_group_limit', [0, -1])
def test_session_rejects_nonpositive_row_group_limits(
    tmp_path: Path, row_group_limit: int
) -> None:
    """Opening a session requires a strictly positive row-group bound."""
    session = parquet_writer.B3ParquetWriterSession(
        row_group_limit=row_group_limit
    )

    with pytest.raises(ValueError, match='row_group_limit must be positive'):
        session.open(
            tmp_path / 'quotes.parquet', parquet_writer.build_b3_schema()
        )
    assert session.state == 'NEW'


def test_unopened_session_rejects_writes_and_validation() -> None:
    """Operations before open fail cleanly without touching the filesystem."""
    session = parquet_writer.B3ParquetWriterSession()

    with pytest.raises(RuntimeError, match='not open'):
        session.write_batches([pa.record_batch({'a': [1]})])
    with pytest.raises(RuntimeError, match='no artifact'):
        session.validate()
