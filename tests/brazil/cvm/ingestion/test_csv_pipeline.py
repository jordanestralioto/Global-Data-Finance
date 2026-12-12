"""Integration coverage for the CVM two-pass Arrow CSV pipeline."""

from __future__ import annotations

import hashlib
import tracemalloc
import zipfile
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from globaldatafinance.brazil.cvm.ingestion.content_defects import (
    CvmContentError,
)
from globaldatafinance.brazil.cvm.ingestion.content_fingerprint import (
    RecordDigest,
)
from globaldatafinance.brazil.cvm.ingestion.csv_pipeline import (
    CvmCsvParquetPipeline,
    inference,
)
from globaldatafinance.brazil.cvm.ingestion.csv_pipeline import (
    models as csv_models,
)
from globaldatafinance.brazil.cvm.ingestion.csv_pipeline import (
    records as csv_records,
)
from globaldatafinance.brazil.cvm.ingestion.csv_pipeline.source import (
    ReopenableCsvSource,
)
from globaldatafinance.macro_exceptions import ExtractionError

pytestmark = pytest.mark.integration


def _convert(
    tmp_path: Path,
    contents: bytes,
    *,
    member_name: str = 'source.csv',
) -> tuple[Path, csv_models.CsvPipelineResult]:
    """Write one ZIP member and run its pipeline inside private staging."""
    archive = tmp_path / 'source.zip'
    staging = tmp_path / 'staging'
    output = staging / 'source.parquet'
    staging.mkdir()
    with zipfile.ZipFile(archive, 'w') as zip_file:
        zip_file.writestr(member_name, contents)
    result = CvmCsvParquetPipeline(archive, member_name).convert(
        staged_path=output,
        staging_dir=staging,
    )
    return output, result


def test_exact_text_preserves_decimals_after_the_first_row_group(
    tmp_path: Path,
) -> None:
    """Late decimals retain exact text across row-group boundaries."""
    data_rows = [f'{index};{index}' for index in range(50_000)]
    data_rows.append('50000;1.5')
    output, result = _convert(
        tmp_path,
        ('id;value\n' + '\n'.join(data_rows) + '\n').encode(),
    )

    parquet = pq.ParquetFile(output)
    assert result.rows == 50_001
    assert result.row_groups == (50_000, 1)
    assert parquet.schema_arrow == pa.schema(
        [pa.field('id', pa.string()), pa.field('value', pa.string())]
    )
    assert parquet.read_row_group(1).to_pylist() == [
        {'id': '50000', 'value': '1.5'}
    ]


def test_exact_text_preserves_mixed_tokens_and_explicit_empty_fields(
    tmp_path: Path,
) -> None:
    """Mixed scalar spellings and explicit empty fields keep every field."""
    output, result = _convert(
        tmp_path,
        b'late_text;late_unsigned;late_signed;short\n'
        b'1;1;-9223372036854775808;10\n'
        b'1.5;18446744073709551616;-9223372036854775809;11\n'
        b'true;true;-1;12\n'
        b';; ;13\n'
        b'word;word;word;14\n'
        b'18446744073709551616;1.5;false;15\n'
        b'-9223372036854775809;;;16\n'
        b'17;18;;\n',
    )

    parquet = pq.ParquetFile(output)
    assert result.rows == 8
    assert parquet.schema_arrow == pa.schema(
        [
            pa.field('late_text', pa.string()),
            pa.field('late_unsigned', pa.string()),
            pa.field('late_signed', pa.string()),
            pa.field('short', pa.string()),
        ]
    )
    assert pq.read_table(output).to_pylist() == [
        {
            'late_text': '1',
            'late_unsigned': '1',
            'late_signed': '-9223372036854775808',
            'short': '10',
        },
        {
            'late_text': '1.5',
            'late_unsigned': '18446744073709551616',
            'late_signed': '-9223372036854775809',
            'short': '11',
        },
        {
            'late_text': 'true',
            'late_unsigned': 'true',
            'late_signed': '-1',
            'short': '12',
        },
        {
            'late_text': '',
            'late_unsigned': '',
            'late_signed': ' ',
            'short': '13',
        },
        {
            'late_text': 'word',
            'late_unsigned': 'word',
            'late_signed': 'word',
            'short': '14',
        },
        {
            'late_text': '18446744073709551616',
            'late_unsigned': '1.5',
            'late_signed': 'false',
            'short': '15',
        },
        {
            'late_text': '-9223372036854775809',
            'late_unsigned': '',
            'late_signed': '',
            'short': '16',
        },
        {
            'late_text': '17',
            'late_unsigned': '18',
            'late_signed': '',
            'short': '',
        },
    ]


def test_header_only_csv_writes_empty_text_schema_without_pandas_metadata(
    tmp_path: Path,
) -> None:
    """Header-only regulatory files remain valid, explicit empty datasets."""
    output, result = _convert(tmp_path, b'first;second\n')

    parquet = pq.ParquetFile(output)
    assert result.rows == 0
    assert result.row_groups == ()
    assert parquet.metadata.num_rows == 0
    assert parquet.metadata.num_row_groups == 0
    assert parquet.schema_arrow == pa.schema(
        [pa.field('first', pa.string()), pa.field('second', pa.string())]
    )
    assert parquet.schema_arrow.metadata[b'cvm.contract'] == b'exact-text-v1'


def test_cp1252_is_spooled_losslessly_and_quotes_remain_literal(
    tmp_path: Path,
) -> None:
    """The fixed QUOTE_NONE dialect preserves literal quote characters."""
    output, _ = _convert(
        tmp_path,
        b'name;note\nJo\xe3o;\x80 \x93quoted\x94\n',
    )

    assert pq.read_table(output).to_pylist() == [
        {'name': 'João', 'note': '€ “quoted”'}
    ]


def test_latin1_undefined_cp1252_bytes_are_preserved_losslessly(
    tmp_path: Path,
) -> None:
    """A CP1252 undefined byte chooses Latin-1 instead of replacement text."""
    output, _ = _convert(tmp_path, b'text\n\x81\n')

    assert pq.read_table(output).to_pylist() == [{'text': '\x81'}]


def test_boolean_spelling_preserves_all_case_variants(
    tmp_path: Path,
) -> None:
    """Boolean-like text keeps its exact case without conversion."""
    output, _ = _convert(tmp_path, b'flag\nTrUe\nfAlSe\n')

    assert pq.read_table(output).to_pylist() == [
        {'flag': 'TrUe'},
        {'flag': 'fAlSe'},
    ]


@pytest.mark.parametrize(
    ('contents', 'message'),
    [
        (
            b'first;second;third\n1;2;3\n4;5\n',
            'CSV structure error source=source.zip; member=source.csv; '
            'record=2; line=3; expected_fields=3; observed_fields=2; '
            "value='4;5'",
        ),
        (
            b'first;second;third\n1;2;3\n\n',
            'CSV blank line source=source.zip; member=source.csv; '
            'record=2; line=3; expected_fields=3; observed_fields=1; '
            "value=''",
        ),
        (
            b'first;second;third\r\n\r\n1;2;3\r\n',
            'CSV blank line source=source.zip; member=source.csv; '
            'record=1; line=2; expected_fields=3; observed_fields=1; '
            "value=''",
        ),
        (
            b'first;second\r1;2\r\r',
            'CSV blank line source=source.zip; member=source.csv; '
            'record=2; line=3; expected_fields=2; observed_fields=1; '
            "value=''",
        ),
    ],
)
def test_short_and_blank_rows_are_rejected_without_output(
    tmp_path: Path, contents: bytes, message: str
) -> None:
    """A record missing fields is a located content defect, never padded."""
    with pytest.raises(CvmContentError) as raised:
        _convert(tmp_path, contents)

    assert raised.value.message == message
    assert raised.value.member == 'source.csv'
    assert not (tmp_path / 'staging' / 'source.parquet').exists()


@pytest.mark.parametrize(
    'contents',
    [b'a;b\n1;2\n', b'a;b\r\n1;2\r\n', b'a;b\r1;2\r', b'a;b\n1;2'],
)
def test_single_final_terminator_is_not_a_blank_line(
    tmp_path: Path, contents: bytes
) -> None:
    """LF, CRLF, CR, or no final terminator keeps exactly one record."""
    output, result = _convert(tmp_path, contents)

    assert result.rows == 1
    assert pq.read_table(output).to_pylist() == [{'a': '1', 'b': '2'}]


def test_short_row_after_many_complete_rows_reports_its_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A late short record is located after bounded reads of earlier rows."""
    monkeypatch.setattr(csv_records, 'READ_BYTES', 64)
    contents = b'id;value\n' + b'1;2\n' * 20_000 + b'3\n'

    with pytest.raises(
        CvmContentError,
        match=r'record=20001; line=20002; expected_fields=2; '
        r"observed_fields=1; value='3'$",
    ):
        _convert(tmp_path, contents)


@pytest.mark.parametrize('read_bytes', [1, 5, 1024 * 1024])
def test_mixed_terminators_keep_the_exact_text_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, read_bytes: int
) -> None:
    """Records split across reads hash exactly like the decoded text."""
    monkeypatch.setattr(csv_records, 'READ_BYTES', read_bytes)
    output, result = _convert(
        tmp_path, 'id;nome;valor\r\n1;ação;\r2;;\n;;\r\n3;€;9'.encode()
    )
    expected_digest = hashlib.sha256(
        'exact-text-v1\x00id;nome;valor\n1;ação;\n2;;\n;;\n3;€;9\n'.encode()
    ).hexdigest()

    assert result.rows == 4
    assert result.schema.metadata[b'cvm.content-sha256'] == (
        expected_digest.encode()
    )
    assert pq.read_table(output).to_pylist() == [
        {'id': '1', 'nome': 'ação', 'valor': ''},
        {'id': '2', 'nome': '', 'valor': ''},
        {'id': '', 'nome': '', 'valor': ''},
        {'id': '3', 'nome': '€', 'valor': '9'},
    ]


def test_excess_field_reports_its_record_after_earlier_read_blocks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Record numbering continues across bounded reads of the member."""
    monkeypatch.setattr(csv_records, 'READ_BYTES', 4)

    with pytest.raises(
        ExtractionError,
        match=r'record=3; line=4; expected_fields=2; observed_fields=3; '
        r"value='5;6;7'",
    ):
        _convert(tmp_path, b'id;value\n1;2\n3;4\n5;6;7\n8;9\n')


def test_one_column_blank_physical_row_is_preserved_as_empty_text(
    tmp_path: Path,
) -> None:
    """A blank one-column record remains exact empty text."""
    output, result = _convert(tmp_path, b'value\n\n')

    assert result.rows == 1
    assert pq.read_table(output).to_pylist() == [{'value': ''}]


def test_excess_fields_fail_with_source_context_and_never_write_output(
    tmp_path: Path,
) -> None:
    """A wider record cannot silently shift regulatory columns."""
    archive = tmp_path / 'source.zip'
    staging = tmp_path / 'staging'
    output = staging / 'source.parquet'
    staging.mkdir()
    with zipfile.ZipFile(archive, 'w') as zip_file:
        zip_file.writestr('source.csv', b'first;second\n1;2;3\n')

    with pytest.raises(
        ExtractionError, match='expected_fields=2; observed_fields=3'
    ):
        CvmCsvParquetPipeline(archive, 'source.csv').convert(
            staged_path=output,
            staging_dir=staging,
        )

    assert not output.exists()


def test_integer_boundaries_keep_exact_text_without_coercion(
    tmp_path: Path,
) -> None:
    """Large integers are never rounded into floating-point representation."""
    output, _ = _convert(
        tmp_path,
        b'signed;unsigned;too_large\n-1;9223372036854775808;18446744073709551616\n',
    )

    assert pq.ParquetFile(output).schema_arrow == pa.schema(
        [
            pa.field('signed', pa.string()),
            pa.field('unsigned', pa.string()),
            pa.field('too_large', pa.string()),
        ]
    )
    assert pq.read_table(output).to_pylist()[0]['too_large'] == (
        '18446744073709551616'
    )


def test_signed_integer_boundaries_and_blank_records_remain_text(
    tmp_path: Path,
) -> None:
    """Integer limits and blank fields retain source representation."""
    output, _ = _convert(
        tmp_path,
        b'value\n9223372036854775807\n-9223372036854775808\n\n',
    )

    parquet = pq.ParquetFile(output)
    assert parquet.schema_arrow == pa.schema([pa.field('value', pa.string())])
    assert pq.read_table(output).to_pylist() == [
        {'value': '9223372036854775807'},
        {'value': '-9223372036854775808'},
        {'value': ''},
    ]


def test_mixed_integer_and_text_is_preserved_as_text(tmp_path: Path) -> None:
    """Incompatible scalar classes use a lossless string column."""
    output, _ = _convert(tmp_path, b'value\n9223372036854775807\nunknown\n')

    parquet = pq.ParquetFile(output)
    assert parquet.schema_arrow == pa.schema([pa.field('value', pa.string())])
    assert pq.read_table(output).to_pylist() == [
        {'value': '9223372036854775807'},
        {'value': 'unknown'},
    ]


def test_arbitrary_width_integer_is_preserved_as_text_without_python_int_limit(
    tmp_path: Path,
) -> None:
    """An integer beyond Python's digit guard stays lossless text."""
    oversized = '9' * 5_000
    output, _ = _convert(tmp_path, f'value\n{oversized}\n'.encode())

    parquet = pq.ParquetFile(output)
    assert parquet.schema_arrow == pa.schema([pa.field('value', pa.string())])
    assert pq.read_table(output).to_pylist() == [{'value': oversized}]


def test_leading_plus_integer_like_value_is_preserved_as_string(
    tmp_path: Path,
) -> None:
    """Leading plus integer-like text stays lossless string for Arrow."""
    output, _ = _convert(tmp_path, b'ddd\n11\n+31\n21\n\n')

    parquet = pq.ParquetFile(output)
    assert parquet.schema_arrow == pa.schema([pa.field('ddd', pa.string())])
    assert pq.read_table(output).to_pylist() == [
        {'ddd': '11'},
        {'ddd': '+31'},
        {'ddd': '21'},
        {'ddd': ''},
    ]


def test_signed_decimals_and_scientific_notation_remain_exact_text(
    tmp_path: Path,
) -> None:
    """Decimal precision, signs, and exponents retain their source text."""
    output, _ = _convert(
        tmp_path,
        b'value\n+1.5\n-2.5\n1e5\n-3.2e-2\n',
    )

    parquet = pq.ParquetFile(output)
    assert parquet.schema_arrow == pa.schema([pa.field('value', pa.string())])
    assert pq.read_table(output).to_pylist() == [
        {'value': '+1.5'},
        {'value': '-2.5'},
        {'value': '1e5'},
        {'value': '-3.2e-2'},
    ]


def test_complete_rows_keep_bounded_python_allocations_and_exact_digest(
    tmp_path: Path,
) -> None:
    """Hashing many wide records streams without materializing the block."""
    row_count = 20_000
    columns = tuple(f'c{index}' for index in range(32))
    row = ('1', 'val', *([''] * 30))
    payload = (
        ';'.join(columns) + '\n' + (';'.join(row) + '\n') * row_count
    ).encode()
    archive = tmp_path / 'complete.zip'
    with zipfile.ZipFile(archive, 'w') as zip_file:
        zip_file.writestr('complete.csv', payload)

    expected_digest = RecordDigest(columns)
    for _ in range(row_count):
        expected_digest.update(row)

    source = ReopenableCsvSource(archive, 'complete.csv')
    plan = csv_models.EncodingPlan(
        encoding='utf-8',
        has_utf8_bom=False,
        needs_utf8_spool=False,
        source_member='complete.csv',
    )
    tracemalloc.start()
    try:
        analysis = inference.analyse_csv(source, None, plan)
        _, analyse_peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert analysis.rows == row_count
    assert analysis.header == columns
    assert analysis.content_sha256 == expected_digest.hexdigest()
    assert analyse_peak < 1_500_000

    e2e_dir = tmp_path / 'e2e'
    e2e_dir.mkdir()
    output, result = _convert(e2e_dir, payload)
    assert result.rows == row_count
    assert pq.ParquetFile(output).metadata.num_rows == row_count
