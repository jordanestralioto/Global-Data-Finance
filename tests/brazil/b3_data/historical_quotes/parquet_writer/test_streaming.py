"""Persistent Arrow session regressions for B3 row groups."""

from pathlib import Path
from types import SimpleNamespace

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
from globaldatafinance.macro_exceptions import ExtractionError
from tests.support.builders import build_cotahist_record

pytestmark = pytest.mark.integration


def _batches(
    indices: list[int],
    schema: pa.Schema,
    *,
    blank_optional: bool = False,
) -> list[pa.RecordBatch]:
    """Build canonical Arrow batches for session persistence tests."""
    parser = CotahistParserB3()
    rows = []
    for index in indices:
        source = build_cotahist_record(ticker=f'T{index:05d}')
        if blank_optional:
            source = (
                source[:10]
                + '  '
                + source[12:27]
                + (' ' * 22)
                + source[49:202]
                + (' ' * 8)
                + source[210:230]
                + (' ' * 12)
                + source[242:]
            )
        row = parser.parse_line_to_csv_row(
            source,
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


def test_session_flushes_bounded_row_groups_and_releases_pending_batches(
    tmp_path: Path,
) -> None:
    """No reopen/append cycle is needed to write multiple groups."""
    output = tmp_path / 'quotes.parquet'
    schema = parquet_writer.build_b3_schema()
    session = parquet_writer.B3ParquetWriterSession(row_group_limit=2).open(
        output, schema
    )

    session.write_batches(_batches([1, 2, 3], schema))
    session.close()

    metadata = pq.ParquetFile(output).metadata
    assert session._pending_batches == []
    assert session._pending_rows == 0
    assert session.rows_written == metadata.num_rows == 3
    assert [metadata.row_group(index).num_rows for index in range(2)] == [2, 1]


def test_session_lifecycle_rejects_reopen_and_keeps_new_close_nonterminal(
    tmp_path: Path,
) -> None:
    """NEW can recover from its required-open error, CLOSED cannot reopen."""
    session = parquet_writer.B3ParquetWriterSession()

    with pytest.raises(RuntimeError, match='has not been opened'):
        session.close()
    assert session.state == 'NEW'

    session.open(tmp_path / 'quotes.parquet', parquet_writer.build_b3_schema())
    session.close()

    assert session.state == 'CLOSED'
    session.close()
    with pytest.raises(RuntimeError, match='only be opened from NEW'):
        session.open(
            tmp_path / 'other.parquet', parquet_writer.build_b3_schema()
        )


def test_failed_open_clears_partial_state_and_can_be_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A constructor failure leaves no half-open session state behind."""

    def fail_writer_construction(*_args: object, **_kwargs: object) -> object:
        raise OSError('writer construction failed')

    failing_parquet = SimpleNamespace(ParquetWriter=fail_writer_construction)
    monkeypatch.setattr(
        parquet_writer.session,
        '_get_arrow',
        lambda: (pa, object(), failing_parquet),
    )
    session = parquet_writer.B3ParquetWriterSession()
    schema = parquet_writer.build_b3_schema()

    with pytest.raises(OSError, match='writer construction failed'):
        session.open(tmp_path / 'failed.parquet', schema)

    assert session.state == 'NEW'
    assert session.path is None
    assert session.schema is None
    assert session._writer is None
    assert not (tmp_path / 'failed.parquet').exists()

    monkeypatch.undo()
    session.open(tmp_path / 'retry.parquet', schema).close()
    assert session.state == 'CLOSED'


def test_failed_close_is_terminal_and_clears_pending_batches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Validation errors close the resource and forbid a second open."""
    schema = parquet_writer.build_b3_schema()
    session = parquet_writer.B3ParquetWriterSession().open(
        tmp_path / 'quotes.parquet', schema
    )
    session.write_batches(_batches([1], schema))

    def fail_validation() -> None:
        raise ExtractionError('B3 Parquet', 'injected validation failure')

    monkeypatch.setattr(session, 'validate', fail_validation)
    with pytest.raises(ExtractionError, match='injected validation failure'):
        session.close()

    assert session.state == 'CLOSED'
    assert session._writer is None
    assert session._pending_batches == []
    with pytest.raises(RuntimeError, match='only be opened from NEW'):
        session.open(
            tmp_path / 'other.parquet', parquet_writer.build_b3_schema()
        )


def test_session_rejects_batches_with_a_different_schema(
    tmp_path: Path,
) -> None:
    """A source schema mismatch stops the merge before publication."""
    session = parquet_writer.B3ParquetWriterSession().open(
        tmp_path / 'quotes.parquet', parquet_writer.build_b3_schema()
    )
    invalid = pa.record_batch({'wrong': [1]})

    with pytest.raises(ExtractionError, match='schema is incompatible'):
        session.write_batches([invalid])

    session.close()


def test_session_preserves_empty_optional_strings_as_empty_strings(
    tmp_path: Path,
) -> None:
    """Empty B3 text fields are distinct from absent nullable values."""
    output = tmp_path / 'quotes.parquet'
    schema = parquet_writer.build_b3_schema()
    session = parquet_writer.B3ParquetWriterSession().open(output, schema)

    session.write_batches(_batches([1], schema, blank_optional=True))
    session.close()

    row = pq.read_table(output).to_pylist()[0]
    assert row['codigo_bdi'] == ''
    assert row['nome_resumido'] == ''
    assert row['especificacao_papel'] == ''
    assert row['codigo_isin'] == ''
    assert row['data_vencimento'] is None


def test_canonical_row_rejects_reserved_null_sentinel() -> None:
    """The private null marker cannot be smuggled in as real B3 data."""
    reserved = '__GLOBALDATAFINANCE_NULL__'
    schema = parquet_writer.build_b3_schema()

    row: list[str | bytes] = [''] * len(schema.names)
    row[schema.get_field_index('ticker')] = reserved
    row[schema.get_field_index('registro_original')] = bytes(245)
    with pytest.raises(ExtractionError, match='row=1; column='):
        parquet_writer.B3ParquetWriterSession._csv_rows_to_batches(
            [tuple(row)], schema
        )
