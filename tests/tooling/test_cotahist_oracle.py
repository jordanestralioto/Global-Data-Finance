"""Independent COTAHIST raw-to-Parquet acceptance checks."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from decimal import Decimal, localcontext
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from globaldatafinance import HistoricalQuotesB3
from globaldatafinance.brazil.b3_data.historical_quotes import (
    cotahist_parser,
)
from scripts.cotahist_oracle import OracleMismatchError, reconcile_sources
from scripts.cotahist_oracle.manifest_validation import read_manifest
from scripts.cotahist_oracle.row_decoder import decode_field
from scripts.cotahist_oracle.schema import (
    FIELD_DEFINITIONS,
    FieldDefinition,
    independent_schema,
    validate_schema,
)
from scripts.cotahist_oracle.source_reader import (
    SourceFacts,
    inspect_source,
    validate_header,
    validate_trailer,
)
from tests.support.builders import (
    build_cotahist_header,
    build_cotahist_record,
    build_cotahist_trailer,
    write_cotahist_txt,
    write_cotahist_zip,
)


def _scalar_route(record: str) -> str:
    """Keep the width while a control byte routes the quote to scalar rules."""
    return record[:27] + 'A\tB'.ljust(12) + record[39:]


def _extract_all_markets(
    source_directory: Path, output_directory: Path
) -> dict:
    result = HistoricalQuotesB3().extract(
        path_of_docs=str(source_directory),
        assets_list=['todos'],
        initial_year=2024,
        last_year=2024,
        destination_path=str(output_directory),
        output_filename='oracle-check',
        verbose=False,
    )
    return dict(result)


@pytest.mark.integration
def test_oracle_reconciles_utf8_source_bytes_and_encoding_warning(
    tmp_path: Path,
) -> None:
    """Read past multiple UTF-8 accents and verify the physical source hash."""
    source = tmp_path / 'COTAHIST_A2024.TXT'
    quote = build_cotahist_record(market='017')
    quote = quote[:27] + 'AÇÕES AÇÚCAR' + quote[39:]
    payload = '\r\n'.join(
        [
            build_cotahist_header(2024),
            quote,
            build_cotahist_trailer(2024, 1),
        ]
    ).encode('utf-8')
    source.write_bytes(payload)
    result = _extract_all_markets(tmp_path, tmp_path / 'output')
    assert result['success'] is True, result['errors']

    output = Path(result['output_file'])
    checked = reconcile_sources([source], output, public_result=result)

    assert checked['verifiedRows'] == 1
    row = pq.read_table(output).to_pylist()[0]
    assert row['nome_resumido'] == 'AÇÕES AÇÚCAR'
    assert (
        row['registro_original'].decode('latin-1').encode('utf-8')
        == payload.splitlines()[1]
    )
    assert row['id_fonte'] == hashlib.sha256(payload).hexdigest()


@pytest.mark.integration
def test_oracle_reconciles_every_source_field_and_public_report(
    tmp_path: Path,
) -> None:
    """A complete public extraction matches an independent raw decoder."""
    source = write_cotahist_zip(
        tmp_path,
        year=2024,
        records=[build_cotahist_record(year=2024, ticker='PETR4')],
    )
    output_directory = tmp_path / 'output'
    output_directory.mkdir()

    result = _extract_all_markets(tmp_path, output_directory)
    reconciliation = reconcile_sources(
        [source], Path(result['output_file']), public_result=result
    )

    assert reconciliation['rawQuotes'] == 1
    assert reconciliation['selectedQuotes'] == 1
    assert reconciliation['verifiedRows'] == 1
    assert reconciliation['previousTwentyFieldsEqual'] is True


@pytest.mark.integration
@pytest.mark.parametrize('scalar', [False, True], ids=['columnar', 'scalar'])
def test_oracle_detects_a_production_parser_offset_regression(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scalar: bool
) -> None:
    """The independent offsets expose a self-consistent parser mistake."""
    record = build_cotahist_record(year=2024, ticker='PETR4')
    source = write_cotahist_zip(
        tmp_path,
        year=2024,
        records=[_scalar_route(record) if scalar else record],
    )
    output_directory = tmp_path / 'output'
    output_directory.mkdir()
    plan = list(cotahist_parser.field_conversion.FIELD_PLAN)
    price_index = next(
        index
        for index, (field, _source_slice, _normalizer) in enumerate(plan)
        if field.name == 'preco_abertura'
    )
    definition, _source_slice, normalizer = plan[price_index]
    price_start = definition.start
    price_stop = definition.stop
    assert price_start is not None
    assert price_stop is not None
    shifted = replace(definition, start=price_start + 1, stop=price_stop + 1)
    plan[price_index] = (
        shifted,
        slice(price_start + 1, price_stop + 1),
        normalizer,
    )
    monkeypatch.setattr(
        cotahist_parser.field_conversion, 'FIELD_PLAN', tuple(plan)
    )
    monkeypatch.setattr(
        cotahist_parser.columnar_fields,
        '_SOURCE_FIELDS',
        tuple(
            shifted if field.name == shifted.name else field
            for field in cotahist_parser.columnar_fields._SOURCE_FIELDS
        ),
    )

    result = _extract_all_markets(tmp_path, output_directory)

    assert result['success'] is True
    with pytest.raises(
        OracleMismatchError, match='field preco_abertura differs'
    ):
        reconcile_sources(
            [source], Path(result['output_file']), public_result=result
        )


@pytest.mark.integration
def test_oracle_detects_a_self_consistent_production_scale_regression(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Independent decimals expose a wrong scalar scale with equal digests."""
    source = write_cotahist_zip(
        tmp_path,
        year=2024,
        records=[_scalar_route(build_cotahist_record(year=2024))],
    )
    output = tmp_path / 'output'
    normalize = cotahist_parser.field_conversion.normalize_decimal

    def wrong_scale(
        raw_value: str,
        scale: int,
        context=None,
        *,
        field_name: str = 'decimal',
    ) -> str:
        if field_name == 'preco_abertura':
            value = normalize(raw_value, 1, context, field_name=field_name)
            return format(Decimal(value), '.2f')
        return normalize(raw_value, scale, context, field_name=field_name)

    monkeypatch.setattr(
        cotahist_parser.field_conversion, 'normalize_decimal', wrong_scale
    )

    result = _extract_all_markets(tmp_path, output)

    assert result['success'] is True
    assert result['integrity']['status'] == 'passed'
    with pytest.raises(
        OracleMismatchError, match='field preco_abertura differs'
    ):
        reconcile_sources(
            [source], Path(result['output_file']), public_result=result
        )


@pytest.mark.integration
def test_oracle_covers_txt_blank_lines_block_lot_and_unknown_markets(
    tmp_path: Path,
) -> None:
    """The independent reader retains controls, lines, and every market."""
    source = write_cotahist_txt(
        tmp_path,
        year=2024,
        records=[
            build_cotahist_record(year=2024, ticker='BBT1', market='021'),
            build_cotahist_record(year=2024, ticker='MYSTERY', market='999'),
        ],
    )
    contents = source.read_bytes().replace(b'\n', b'\r\n')
    source.write_bytes(contents.replace(b'\r\n01', b'\r\n\r\n01', 1))
    output_directory = tmp_path / 'output'
    output_directory.mkdir()

    result = _extract_all_markets(tmp_path, output_directory)
    reconciliation = reconcile_sources(
        [source],
        Path(result['output_file']),
        public_result=result,
        expected_checksums={
            source.name: hashlib.sha256(source.read_bytes()).hexdigest()
        },
        batch_size=1,
    )

    assert reconciliation['marketCounts'] == {'021': 1, '999': 1}
    assert reconciliation['unknownMarketCounts'] == {'999': 1}
    assert reconciliation['blockLotRowsByYear'] == {2024: 1}
    assert reconciliation['blankLines'] == {source.name: 1}
    assert reconciliation['sourceChecksums'][0]['source'] == source.name


@pytest.mark.unit
def test_oracle_rejects_empty_ranges_and_bad_source_identity(
    tmp_path: Path,
) -> None:
    """The independent executor rejects invalid invocation and file names."""
    with pytest.raises(ValueError, match='batch_size'):
        reconcile_sources(
            [tmp_path / 'COTAHIST_A2024.TXT'], tmp_path, batch_size=0
        )
    with pytest.raises(ValueError, match='at least one'):
        reconcile_sources([], tmp_path)
    with pytest.raises(
        OracleMismatchError, match='invalid COTAHIST input path'
    ):
        inspect_source(tmp_path / 'other.txt')


@pytest.fixture
def source_facts(tmp_path: Path) -> SourceFacts:
    """Supply an independent reader state for one COTAHIST source."""
    return SourceFacts(
        path=tmp_path / 'COTAHIST_A2024.TXT',
        year=2024,
        member='',
        outer_sha256='',
        content_sha256='',
        uncompressed_bytes=0,
    )


@pytest.mark.parametrize(
    ('first_encoding', 'second_encoding'),
    [('latin-1', 'utf-8'), ('utf-8', 'latin-1')],
)
@pytest.mark.unit
def test_oracle_rejects_mixed_quotation_encodings(
    source_facts: SourceFacts, first_encoding: str, second_encoding: str
) -> None:
    """The second accented quote cannot use a different source encoding."""
    quote = build_cotahist_record()
    quote = quote[:27] + 'Â' + quote[28:]

    assert source_facts.layout_record(
        quote.encode(first_encoding), 2
    ) == quote.encode('latin-1')
    with pytest.raises(
        OracleMismatchError,
        match=r'^COTAHIST_A2024\.TXT: mixed encodings at line 3$',
    ):
        source_facts.layout_record(quote.encode(second_encoding), 3)


@pytest.mark.parametrize(
    ('physical_record', 'message'),
    [
        pytest.param(
            b'01' + b' ' * 242,
            'expected a 245-byte record',
            id='short-quote',
        ),
        pytest.param(
            b'99' + 'Â'.encode() + b' ' * 242,
            'expected a 245-byte record',
            id='wide-trailer',
        ),
        pytest.param(
            b'01\xc2 ' + b' ' * 242,
            'invalid encoding',
            id='invalid-utf8',
        ),
        pytest.param(
            b'01' + '€'.encode() + b' ' * 242,
            'invalid encoding',
            id='not-representable-in-latin1',
        ),
        pytest.param(
            b'01' + 'ÂÂ'.encode() + b' ' * 240,
            'expected 245 characters',
            id='too-short-after-conversion',
        ),
        pytest.param(
            b'01' + 'Â'.encode() + b' ' * 243,
            'expected 245 characters',
            id='too-wide-after-conversion',
        ),
    ],
)
@pytest.mark.unit
def test_oracle_rejects_invalid_physical_records(
    source_facts: SourceFacts, physical_record: bytes, message: str
) -> None:
    """Only an exact Latin-1 layout or a lossless UTF-8 quote is accepted."""
    with pytest.raises(
        OracleMismatchError, match=rf'^COTAHIST_A2024\.TXT: line 2: {message}$'
    ):
        source_facts.layout_record(physical_record, 2)


@pytest.mark.unit
def test_oracle_control_and_numeric_decoders_are_exact(
    source_facts: SourceFacts,
) -> None:
    """Control, decimal, date, and text rules are independently explicit."""
    header = build_cotahist_header(2024).encode()
    trailer = build_cotahist_trailer(2024, 1).encode()
    assert validate_header(header, source_facts, 1).year == 2024
    source_facts.header = header
    source_facts.quote_count = 1
    validate_trailer(trailer, source_facts, 3)
    assert source_facts.declared_count == 3

    by_name = {field.name: field for field in FIELD_DEFINITIONS}
    assert decode_field(
        by_name['preco_abertura'], b'0000000012345', 2024, 'x', 2
    ) == Decimal('123.45')
    assert decode_field(
        by_name['preco_exercicio_pontos'],
        b'0000012345678',
        2024,
        'x',
        2,
    ) == Decimal('12.345678')
    assert (
        decode_field(by_name['data_vencimento'], b'00000000', 2024, 'x', 2)
        is None
    )
    assert (
        decode_field(by_name['data_vencimento'], b'        ', 2024, 'x', 2)
        is None
    )
    assert (
        decode_field(by_name['moeda_referencia'], b' BRL', 2024, 'x', 2)
        == 'BRL'
    )


@pytest.mark.parametrize(
    ('decoder', 'value', 'message'),
    [
        ('market', b'0A0', 'three ASCII digits'),
        ('required_text', b'            ', 'is empty'),
        ('integer', b'00 01', 'ASCII digits'),
        ('integer', b' 0001', 'ASCII digits'),
        ('decimal', b'000000000001 ', 'ASCII digits'),
        ('numeric_code', b'A', 'ASCII digits'),
        ('numeric_code', b' ', 'ASCII digits'),
        ('decimal', b'00000000000A0', 'ASCII digits'),
        ('date', b'20240231', 'not a valid date'),
    ],
)
@pytest.mark.unit
def test_oracle_rejects_invalid_quote_fields(
    decoder: str, value: bytes, message: str
) -> None:
    """The oracle refuses invalid market, text, number, and date fields."""
    field = FieldDefinition(
        name='fixture',
        arrow_type='large_string',
        conversion=decoder,
        scale=2 if decoder == 'decimal' else 0,
    )

    with pytest.raises(OracleMismatchError, match=message):
        decode_field(field, value, 2024, 'fixture', 1)


@pytest.mark.unit
def test_oracle_checks_schema_and_manifest_metadata() -> None:
    """A pandas schema or malformed footer cannot satisfy the oracle."""
    schema = independent_schema().with_metadata({b'pandas': b'{}'})
    with pytest.raises(OracleMismatchError, match='pandas metadata'):
        validate_schema(schema)
    with pytest.raises(OracleMismatchError, match='invalid version'):
        read_manifest(
            {
                b'globaldatafinance.b3.integrity_manifest': (
                    b'{"schema_version": 1}'
                )
            }
        )
    with pytest.raises(OracleMismatchError, match='malformed'):
        read_manifest({b'globaldatafinance.b3.integrity_manifest': b'{bad'})


@pytest.mark.parametrize(
    ('path', 'value'),
    [
        (('logical_schema_fingerprint',), '0' * 64),
        (('layout_reference',), 'incorrect layout'),
        (('selection', 'asset_classes'), ['ações']),
        (('selection', 'market_codes'), ['999']),
        (('sources', 0, 'market_counts'), {}),
        (('sources', 0, 'unknown_market_counts'), {}),
        (('sources', 0, 'warnings'), []),
        (('sources', 0, 'expected_rows_sha256'), '0' * 64),
        (('ordered_content_digests', 0, 'rows_sha256'), '0' * 64),
        (('verification_policy', 'compare'), []),
    ],
)
@pytest.mark.integration
def test_oracle_rejects_tampered_footer_with_unchanged_rows(
    tmp_path: Path, path: tuple[str | int, ...], value: object
) -> None:
    """Exact row equality cannot conceal false persisted audit evidence."""
    source = write_cotahist_zip(
        tmp_path,
        year=2024,
        records=[build_cotahist_record(year=2024, market='999')],
    )
    result = _extract_all_markets(tmp_path, tmp_path / 'output')
    output = Path(result['output_file'])
    table = pq.read_table(output)
    metadata = dict(table.schema.metadata or {})
    key = b'globaldatafinance.b3.integrity_manifest'
    manifest = json.loads(metadata[key])
    target = manifest
    for component in path[:-1]:
        target = target[component]
    target[path[-1]] = value
    metadata[key] = json.dumps(manifest).encode()
    pq.write_table(table.replace_schema_metadata(metadata), output)

    with pytest.raises(OracleMismatchError, match='footer'):
        reconcile_sources([source], output)


@pytest.mark.parametrize(
    ('key', 'value'),
    [
        ('unknown_market_counts', {}),
        ('asset_classes', ['ações']),
        ('requested_years', [2023]),
        ('source_first_trading_date', '2024-12-31'),
        ('output_last_trading_date', '2024-01-01'),
        ('verification_method', 'not completed'),
    ],
)
@pytest.mark.integration
def test_oracle_rejects_false_public_observations(
    tmp_path: Path, key: str, value: object
) -> None:
    """Public audit observations must agree with independently decoded data."""
    source = write_cotahist_zip(
        tmp_path,
        year=2024,
        records=[build_cotahist_record(year=2024, market='999')],
    )
    result = _extract_all_markets(tmp_path, tmp_path / 'output')
    result['integrity'][key] = value

    with pytest.raises(OracleMismatchError, match='public integrity'):
        reconcile_sources(
            [source], Path(result['output_file']), public_result=result
        )


@pytest.mark.integration
def test_oracle_volume_sum_is_independent_of_decimal_context(
    tmp_path: Path,
) -> None:
    """Maximum source-width sums remain exact under low caller precision."""
    record = build_cotahist_record(year=2024, market='021')
    record = record[:170] + '999999999999999999' + record[188:]
    source = write_cotahist_zip(tmp_path, year=2024, records=[record, record])
    result = _extract_all_markets(tmp_path, tmp_path / 'output')

    with localcontext() as context:
        context.prec = 6
        reconciliation = reconcile_sources(
            [source], Path(result['output_file']), public_result=result
        )

    assert reconciliation['blockLotVolumeTotal'] == '19999999999999999.98'
