"""Full readback rejects corrupted persisted B3 contracts and occurrences."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from globaldatafinance.brazil.b3_data.historical_quotes import (
    CotahistParserB3,
    parquet_writer,
)
from globaldatafinance.brazil.b3_data.historical_quotes.catalog import (
    resolve_cotahist_sources,
)
from globaldatafinance.brazil.b3_data.historical_quotes.integrity import (
    B3RecordContext,
)
from globaldatafinance.brazil.b3_data.historical_quotes.layout import (
    B3_FIELD_NAMES,
)
from globaldatafinance.brazil.b3_data.historical_quotes.models import (
    ValidatedCotahistSource,
)
from globaldatafinance.brazil.b3_data.historical_quotes.parquet_writer import (
    audit_metadata as b3_audit,
)
from globaldatafinance.brazil.b3_data.historical_quotes.parquet_writer import (
    schema as b3_schema,
)
from globaldatafinance.brazil.b3_data.historical_quotes.parquet_writer import (
    verification as b3_verification,
)
from globaldatafinance.macro_exceptions import ExtractionError
from tests.support.builders import build_cotahist_record, write_cotahist_txt

pytestmark = pytest.mark.integration


@pytest.fixture
def verified_input(
    tmp_path: Path,
) -> tuple[pa.Table, ValidatedCotahistSource]:
    """Derive row expectations from the source before writing the candidate."""
    records = [
        build_cotahist_record(year=2024, ticker=ticker)
        for ticker in ('PETR4', 'VALE3')
    ]
    write_cotahist_txt(tmp_path, year=2024, records=records)
    source = resolve_cotahist_sources(
        tmp_path,
        expected_years={2024},
        target_tpmerc_codes=set(),
        all_markets=True,
    ).sources[0]
    metadata = b3_audit.build_b3_audit_metadata(
        (source,),
        schema_fingerprint=b3_schema.schema_fingerprint(
            b3_schema.build_b3_schema()
        ),
        requested_years=(2024,),
        asset_classes=('todos',),
        target_tpmerc_codes=set(),
        all_markets=True,
    )
    parser = CotahistParserB3()
    schema = b3_schema.build_b3_schema(metadata)
    rows = [
        row
        for index, record in enumerate(records)
        if (
            row := parser.parse_line_to_csv_row(
                record,
                set(),
                B3RecordContext(source.path.name, '', index + 2, index + 1),
                all_markets=True,
                source_year=source.year,
                source_sha256=source.content_sha256,
            )
        )
        is not None
    ]
    batches = parquet_writer.B3ParquetWriterSession._csv_rows_to_batches(
        rows, schema
    )
    return pa.Table.from_batches(batches, schema=schema), source


def test_readback_proves_source_rows_and_dates(
    tmp_path: Path,
    verified_input: tuple[pa.Table, ValidatedCotahistSource],
) -> None:
    """An unmodified candidate matches all preflight-derived evidence."""
    table, source = verified_input
    output = tmp_path / 'verified.parquet'
    pq.write_table(table, output)

    result = b3_verification.verify_b3_parquet(
        output, expected_schema=table.schema, sources=(source,)
    )

    assert result.row_count == 2
    assert result.source_row_counts == (2,)
    assert result.source_digests == (source.expected_rows_sha256,)
    assert (
        result.first_trading_date
        == result.last_trading_date
        == date(2024, 1, 15)
    )


@pytest.mark.parametrize(
    'manifest_field',
    [
        'layout_reference',
        'requested_years',
        'selection',
        'expected_counts',
        'sources',
        'verification_policy',
    ],
)
def test_readback_rejects_changed_footer_evidence(
    tmp_path: Path,
    verified_input: tuple[pa.Table, ValidatedCotahistSource],
    manifest_field: str,
) -> None:
    """Unchanged logical rows cannot conceal altered dynamic audit facts."""
    table, source = verified_input
    metadata = dict(table.schema.metadata or {})
    manifest = json.loads(metadata[b3_audit.B3_AUDIT_METADATA_KEY])
    manifest[manifest_field] = None
    metadata[b3_audit.B3_AUDIT_METADATA_KEY] = json.dumps(manifest).encode()
    output = tmp_path / 'tampered.parquet'
    pq.write_table(table.replace_schema_metadata(metadata), output)

    with pytest.raises(ExtractionError, match='metadata differs'):
        b3_verification.verify_b3_parquet(
            output, expected_schema=table.schema, sources=(source,)
        )


@pytest.mark.parametrize('manifest', [b'[]', b'null', b'"manifest"', b'{'])
def test_readback_rejects_malformed_manifest(
    tmp_path: Path,
    verified_input: tuple[pa.Table, ValidatedCotahistSource],
    manifest: bytes,
) -> None:
    """Malformed JSON and non-object manifests produce contextual failure."""
    table, source = verified_input
    metadata = dict(table.schema.metadata or {})
    metadata[b3_audit.B3_AUDIT_METADATA_KEY] = manifest
    output = tmp_path / 'malformed.parquet'
    pq.write_table(table.replace_schema_metadata(metadata), output)

    with pytest.raises(ExtractionError, match='manifest is invalid'):
        b3_verification.verify_b3_parquet(
            output, expected_schema=table.schema, sources=(source,)
        )


@pytest.mark.parametrize('mutation', ['drop', 'repeat', 'reorder'])
def test_readback_rejects_changed_source_occurrences(
    tmp_path: Path,
    verified_input: tuple[pa.Table, ValidatedCotahistSource],
    mutation: str,
) -> None:
    """Missing, duplicated, and reordered source occurrences fail readback."""
    table, source = verified_input
    indices = {'drop': [0], 'repeat': [0, 0], 'reorder': [1, 0]}[mutation]
    output = tmp_path / 'occurrences.parquet'
    pq.write_table(table.take(indices), output)

    with pytest.raises(ExtractionError, match=r'row count|digest mismatch'):
        b3_verification.verify_b3_parquet(
            output, expected_schema=table.schema, sources=(source,)
        )


@pytest.mark.parametrize(
    ('column', 'value'),
    [
        ('preco_abertura', Decimal('0.01')),
        ('registro_original', b'X' * 245),
        ('linha_origem', 99),
        ('id_fonte', '0' * 64),
        ('arquivo_origem', 'COTAHIST_A2023.TXT'),
        ('membro_origem', 'wrong.txt'),
        ('ano_origem', 2023),
    ],
)
def test_readback_rejects_changed_values_and_provenance(
    tmp_path: Path,
    verified_input: tuple[pa.Table, ValidatedCotahistSource],
    column: str,
    value: object,
) -> None:
    """Exact financial, binary, and coordinate changes invalidate output."""
    table, source = verified_input
    rows = table.to_pylist()
    rows[0][column] = value
    output = tmp_path / 'values.parquet'
    pq.write_table(pa.Table.from_pylist(rows, schema=table.schema), output)

    with pytest.raises(ExtractionError, match=r'digest mismatch|boundary'):
        b3_verification.verify_b3_parquet(
            output, expected_schema=table.schema, sources=(source,)
        )


def test_metadata_verification_accepts_valid_file_and_returns_row_count(
    tmp_path: Path,
    verified_input: tuple[pa.Table, ValidatedCotahistSource],
) -> None:
    """The metadata contract proves schema, footer, and expected row count."""
    table, source = verified_input
    output = tmp_path / 'metadata.parquet'
    pq.write_table(table, output)

    rows = b3_verification.verify_b3_parquet_metadata(
        output, expected_schema=table.schema, sources=(source,)
    )

    assert rows == 2


@pytest.mark.parametrize(
    ('tamper', 'message'),
    [
        ('footer', 'metadata differs'),
        ('manifest', 'manifest is invalid'),
        ('schema', 'schema readback failed'),
        ('rows', 'row count readback failed'),
    ],
)
def test_metadata_verification_rejects_every_metadata_contract_breach(
    tmp_path: Path,
    verified_input: tuple[pa.Table, ValidatedCotahistSource],
    tamper: str,
    message: str,
) -> None:
    """Footer, manifest, schema, and count breaches fail without row reads."""
    table, source = verified_input
    metadata = dict(table.schema.metadata or {})
    candidate = table
    if tamper == 'footer':
        metadata[b'UNEXPECTED_METADATA'] = b'changed'
    elif tamper == 'manifest':
        metadata[b3_audit.B3_AUDIT_METADATA_KEY] = b'{'
    elif tamper == 'schema':
        candidate = candidate.drop_columns(['ticker'])
    else:
        candidate = candidate.slice(0, 1)
    if tamper not in {'schema', 'rows'}:
        candidate = candidate.replace_schema_metadata(metadata)
    output = tmp_path / 'breach.parquet'
    pq.write_table(candidate, output)

    with pytest.raises(ExtractionError, match=message):
        b3_verification.verify_b3_parquet_metadata(
            output, expected_schema=table.schema, sources=(source,)
        )


def test_metadata_verification_does_not_read_rows_but_full_readback_does(
    tmp_path: Path,
    verified_input: tuple[pa.Table, ValidatedCotahistSource],
) -> None:
    """A value change with intact metadata is the full readback's duty."""
    table, source = verified_input
    rows = table.to_pylist()
    rows[0]['preco_abertura'] = Decimal('0.01')
    output = tmp_path / 'values-only.parquet'
    pq.write_table(pa.Table.from_pylist(rows, schema=table.schema), output)

    assert (
        b3_verification.verify_b3_parquet_metadata(
            output, expected_schema=table.schema, sources=(source,)
        )
        == 2
    )
    with pytest.raises(ExtractionError, match='digest mismatch'):
        b3_verification.verify_b3_parquet(
            output, expected_schema=table.schema, sources=(source,)
        )


@pytest.mark.parametrize('column', B3_FIELD_NAMES)
def test_readback_rejects_a_mutation_in_every_schema_field(
    tmp_path: Path,
    verified_input: tuple[pa.Table, ValidatedCotahistSource],
    column: str,
) -> None:
    """Batch conversion must keep every column in the persisted row digest."""
    table, source = verified_input
    rows = table.to_pylist()
    value = rows[0][column]
    kind = table.schema.field(column).type
    changed: object
    if pa.types.is_date32(kind):
        changed = date(9999, 12, 31) if value is None else date(2024, 2, 29)
    elif pa.types.is_decimal(kind):
        changed = value + Decimal('0.01')
    elif pa.types.is_integer(kind):
        changed = value + 1
    elif pa.types.is_fixed_size_binary(kind):
        changed = b'X' * 245
    else:
        changed = 'altered'
    assert changed != value
    rows[0][column] = changed
    output = tmp_path / 'mutated.parquet'
    pq.write_table(pa.Table.from_pylist(rows, schema=table.schema), output)

    with pytest.raises(ExtractionError, match=r'digest mismatch|boundary'):
        b3_verification.verify_b3_parquet(
            output, expected_schema=table.schema, sources=(source,)
        )


@pytest.mark.parametrize('batch_size', [1, 3, 99])
def test_readback_preserves_source_segments_across_batch_boundaries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, batch_size: int
) -> None:
    """Fully excluded years and duplicates keep distinct source digests."""
    excluded_years = {2021, 2023, 2025}
    records_by_year = {
        year: [
            build_cotahist_record(
                year=year,
                ticker=ticker,
                market='070' if year in excluded_years else '010',
            )
            for ticker in tickers
        ]
        for year, tickers in {
            2021: ('EXCLUDED',),
            2022: ('PETR4', 'VALE3'),
            2023: ('EXCLUDED',),
            2024: ('PETR4', 'PETR4', 'VALE3'),
            2025: ('EXCLUDED',),
        }.items()
    }
    for year, records in records_by_year.items():
        write_cotahist_txt(tmp_path, year=year, records=records)
    sources = resolve_cotahist_sources(
        tmp_path,
        expected_years=set(records_by_year),
        target_tpmerc_codes={'010'},
        all_markets=False,
    ).sources
    metadata = b3_audit.build_b3_audit_metadata(
        sources,
        schema_fingerprint=b3_schema.schema_fingerprint(
            b3_schema.build_b3_schema()
        ),
        requested_years=tuple(records_by_year),
        asset_classes=('ações',),
        target_tpmerc_codes={'010'},
        all_markets=False,
    )
    rows = []
    for source in sources:
        parser = CotahistParserB3()
        for index, record in enumerate(records_by_year[source.year]):
            parsed = parser.parse_line_to_csv_row(
                record,
                {'010'},
                B3RecordContext(source.path.name, '', index + 2, index + 1),
                all_markets=False,
                source_year=source.year,
                source_sha256=source.content_sha256,
            )
            if parsed is not None:
                rows.append(parsed)
    schema = b3_schema.build_b3_schema(metadata)
    batches = parquet_writer.B3ParquetWriterSession._csv_rows_to_batches(
        rows, schema
    )
    table = pa.Table.from_batches(batches, schema=schema)
    output = tmp_path / 'segments.parquet'
    pq.write_table(table, output)
    monkeypatch.setattr(b3_verification, 'RECORD_BATCH_LIMIT', batch_size)

    result = b3_verification.verify_b3_parquet(
        output, expected_schema=table.schema, sources=sources
    )

    assert result.row_count == 5
    assert result.source_row_counts == (0, 2, 0, 3, 0)
    assert result.source_digests == tuple(
        source.expected_rows_sha256 for source in sources
    )
    assert result.first_trading_date == date(2022, 1, 15)
    assert result.last_trading_date == date(2024, 1, 15)


@pytest.mark.parametrize(
    ('column', 'value', 'message'),
    [
        ('linha_origem', 0, 'one-based COTAHIST'),
        ('linha_origem', -1, 'one-based COTAHIST'),
        ('data_pregao', date(2023, 1, 15), 'source trading year'),
    ],
)
def test_vector_coordinates_reject_invalid_values(
    tmp_path: Path,
    verified_input: tuple[pa.Table, ValidatedCotahistSource],
    column: str,
    value: object,
    message: str,
) -> None:
    """Arrow predicates retain the contextual coordinate diagnostics."""
    table, source = verified_input
    rows = table.to_pylist()
    rows[0][column] = value
    output = tmp_path / 'invalid-coordinate.parquet'
    pq.write_table(pa.Table.from_pylist(rows, schema=table.schema), output)
    with pytest.raises(ExtractionError, match=message):
        b3_verification.verify_b3_parquet(
            output, expected_schema=table.schema, sources=(source,)
        )


@pytest.mark.parametrize(
    'column',
    ['data_pregao', 'id_fonte', 'linha_origem', 'registro_original'],
)
def test_required_nulls_fail_before_vector_reductions(
    tmp_path: Path,
    verified_input: tuple[pa.Table, ValidatedCotahistSource],
    column: str,
) -> None:
    """A nullable Arrow reduction cannot hide an invalid required value."""
    table, source = verified_input
    batch = table.to_batches()[0]
    index = table.schema.get_field_index(column)
    arrays = list(batch.columns)
    arrays[index] = pa.array([None, None], type=arrays[index].type)
    damaged = pa.RecordBatch.from_arrays(arrays, schema=table.schema)
    with pytest.raises(ExtractionError, match=f'required column.*{column}'):
        b3_verification._validate_batch(tmp_path, damaged, table.schema)
    assert source.selected_quotes == 2


def test_multiple_coordinate_errors_report_first_row_in_scalar_order(
    tmp_path: Path,
    verified_input: tuple[pa.Table, ValidatedCotahistSource],
) -> None:
    """A later provenance error cannot mask an earlier invalid line."""
    table, source = verified_input
    rows = table.to_pylist()
    rows[0]['linha_origem'] = 0
    rows[0]['data_pregao'] = date(2023, 1, 15)
    rows[1]['id_fonte'] = '0' * 64
    output = tmp_path / 'multiple-errors.parquet'
    pq.write_table(pa.Table.from_pylist(rows, schema=table.schema), output)
    with pytest.raises(ExtractionError, match='one-based COTAHIST'):
        b3_verification.verify_b3_parquet(
            output, expected_schema=table.schema, sources=(source,)
        )


def test_successful_coordinates_never_enter_scalar_diagnostics(
    tmp_path: Path,
    verified_input: tuple[pa.Table, ValidatedCotahistSource],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Valid Arrow segments prove coordinates without a per-row callback."""
    table, source = verified_input
    output = tmp_path / 'native.parquet'
    pq.write_table(table, output)

    def reject_scalar(*_args: object) -> None:
        pytest.fail('Successful coordinates entered scalar diagnostics')

    monkeypatch.setattr(
        b3_verification, '_verify_source_coordinates', reject_scalar
    )
    result = b3_verification.verify_b3_parquet(
        output, expected_schema=table.schema, sources=(source,)
    )
    assert result.source_digests == (source.expected_rows_sha256,)
