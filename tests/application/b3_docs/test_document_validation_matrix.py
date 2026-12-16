"""Reject invalid annual documents before creating publication artifacts."""

import hashlib
import json
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from globaldatafinance import HistoricalQuotesB3
from tests.support.builders import (
    build_cotahist_header,
    build_cotahist_record,
    build_cotahist_trailer,
    write_zip,
)

pytestmark = pytest.mark.integration


def _replace(record: str, start: int, stop: int, value: str) -> str:
    assert len(value) == stop - start
    return record[:start] + value + record[stop:]


def _invalid_documents() -> list[tuple[str, list[str], str]]:
    header = build_cotahist_header(2024)
    quote = build_cotahist_record(year=2024, market='070')
    trailer = build_cotahist_trailer(2024, 1)
    cases = [
        ('missing-header', [quote, trailer], 'record_type'),
        ('missing-trailer', [header, quote], 'trailer'),
        ('repeated-header', [header, header, quote, trailer], 'record_type'),
        ('repeated-trailer', [header, quote, trailer, trailer], 'record_type'),
        (
            'quote-after-trailer',
            [header, quote, trailer, quote],
            'record_type',
        ),
        ('no-quotes', [header, trailer], 'record_type'),
        ('unknown-type', [header, '02' + quote[2:], trailer], 'record_type'),
        ('short-control', [header[:-1], quote, trailer], 'record_length'),
        ('long-quote', [header, quote + ' ', trailer], 'record_length'),
    ]
    for name, index, start, stop, value, field in [
        ('header-name', 0, 2, 15, 'COTAHIST.2023', 'control_filename'),
        ('header-origin', 0, 15, 23, 'INVALID ', 'control_origin'),
        ('header-date', 0, 23, 31, '20240230', 'generation_date'),
        ('header-reserve', 0, 31, 32, 'X', 'header_reserved'),
        ('trailer-name', 2, 2, 15, 'COTAHIST.2023', 'control_filename'),
        ('trailer-origin', 2, 15, 23, 'INVALID ', 'control_origin'),
        ('trailer-date', 2, 23, 31, '20240101', 'trailer_identity'),
        ('trailer-reserve', 2, 42, 43, 'X', 'trailer_reserved'),
        ('trailer-count-text', 2, 31, 42, '0000000000X', 'declared_records'),
        ('trailer-count-wrong', 2, 31, 42, '00000000002', 'record total'),
    ]:
        lines = [header, quote, trailer]
        lines[index] = _replace(lines[index], start, stop, value)
        cases.append((name, lines, field))
    for name, start, stop in [
        ('preco_abertura', 56, 69),
        ('preco_maximo', 69, 82),
        ('preco_minimo', 82, 95),
        ('preco_medio', 95, 108),
        ('preco_fechamento', 108, 121),
        ('melhor_oferta_compra', 121, 134),
        ('melhor_oferta_venda', 134, 147),
        ('numero_negocios', 147, 152),
        ('quantidade_total', 152, 170),
        ('volume_total', 170, 188),
        ('preco_exercicio', 188, 201),
        ('indicador_correcao', 201, 202),
        ('fator_cotacao', 210, 217),
        ('preco_exercicio_pontos', 217, 230),
        ('numero_distribuicao', 242, 245),
    ]:
        for side in ('leading', 'trailing'):
            original = quote[start:stop]
            value = (
                ' ' + original[1:]
                if side == 'leading'
                else original[:-1] + ' '
            )
            cases.append(
                (
                    f'{name}-{side}-space',
                    [header, _replace(quote, start, stop, value), trailer],
                    name,
                )
            )
    cases.append(
        (
            'non-numeric-indicator',
            [header, _replace(quote, 201, 202, 'A'), trailer],
            'indicador_correcao',
        )
    )
    return cases


@pytest.mark.parametrize('extension', ['TXT', 'ZIP'])
@pytest.mark.parametrize(
    ('case', 'lines', 'diagnostic'),
    _invalid_documents(),
    ids=lambda value: value if isinstance(value, str) else None,
)
def test_invalid_document_fails_before_destination_creation(
    tmp_path: Path,
    extension: str,
    case: str,
    lines: list[str],
    diagnostic: str,
) -> None:
    """Excluded markets still undergo every field and document check."""
    sources = tmp_path / case
    sources.mkdir()
    source = sources / f'COTAHIST_A2024.{extension}'
    payload = ('\n'.join(lines) + '\n').encode('latin-1')
    if extension == 'ZIP':
        write_zip(source, {'COTAHIST_A2024.TXT': payload})
    else:
        source.write_bytes(payload)
    destination = tmp_path / 'uncreated-output'

    result = HistoricalQuotesB3().extract(
        path_of_docs=str(sources),
        assets_list=['ações'],
        initial_year=2024,
        last_year=2024,
        destination_path=str(destination),
        verbose=False,
    )

    assert result['success'] is False
    assert result['success_count'] == result['total_records'] == 0
    assert result['output_file'] == ''
    assert result['error_count'] == 1
    assert diagnostic in result['errors'][source.name]
    assert result['integrity']['written_rows'] == 0
    assert result['integrity']['verified_rows'] == 0
    assert not destination.exists()


@pytest.mark.parametrize('extension', ['TXT', 'ZIP'])
@pytest.mark.parametrize('mode', ['fast', 'slow'])
@pytest.mark.parametrize('market', ['010', '017'])
@pytest.mark.parametrize('encoding', ['utf-8', 'latin-1'])
def test_source_encoding_preserves_layout_and_physical_provenance(
    tmp_path: Path, extension: str, mode: str, market: str, encoding: str
) -> None:
    """One input suffices for selected and excluded accented quotations."""
    quote = _replace(
        build_cotahist_record(market=market), 27, 39, 'FROTA OCEÂNI'
    )
    accented = _replace(build_cotahist_record(), 27, 39, 'AÇÕES AÇÚCAR')
    text = (
        '\r\n'.join(
            [
                build_cotahist_header(2024),
                quote,
                accented,
                build_cotahist_trailer(2024, 2),
            ]
        )
        + '\r\n'
    )
    original_payload = text.encode(encoding)
    sources = tmp_path / 'original'
    sources.mkdir()
    original = sources / f'COTAHIST_A2024.{extension}'
    if extension == 'ZIP':
        write_zip(original, {'COTAHIST_A2024.TXT': original_payload})
    else:
        original.write_bytes(original_payload)
    original_bytes = original.read_bytes()
    destination = tmp_path / 'output'

    result = HistoricalQuotesB3().extract(
        path_of_docs=str(sources),
        assets_list=['ações'],
        initial_year=2024,
        last_year=2024,
        destination_path=str(destination),
        processing_mode=mode,
        verbose=False,
    )

    assert result['success'] is True, result['errors']
    expected = (
        [(2, quote), (3, accented)] if market == '010' else [(3, accented)]
    )
    assert result['total_records'] == len(expected)
    table = pq.read_table(result['output_file'])
    evidence = result['integrity']['sources'][0]
    manifest = json.loads(
        table.schema.metadata[b'globaldatafinance.b3.integrity_manifest']
    )
    digest = hashlib.sha256(original_payload).hexdigest()
    assert (
        evidence['outer_sha256'] == hashlib.sha256(original_bytes).hexdigest()
    )
    assert evidence['content_sha256'] == digest
    assert evidence['uncompressed_bytes'] == len(original_payload)
    assert evidence['verified_rows_sha256'] == evidence['expected_rows_sha256']
    warnings = evidence['warnings']
    assert [(w['code'], w['count']) for w in warnings] == (
        [('UTF8_QUOTATIONS', 2)] if encoding == 'utf-8' else []
    )
    assert manifest['sources'][0]['warnings'] == warnings
    for row, (number, line) in zip(table.to_pylist(), expected, strict=True):
        assert row['id_fonte'] == digest
        assert row['arquivo_origem'] == original.name
        assert row['membro_origem'] == (
            'COTAHIST_A2024.TXT' if extension == 'ZIP' else ''
        )
        assert row['linha_origem'] == number
        assert row['nome_resumido'] == line[27:39].rstrip()
        assert row['registro_original'] == line.encode('latin-1')
        assert (
            row['registro_original'].decode('latin-1').encode(encoding)
            == original_payload.splitlines()[number - 1]
        )
    assert original.read_bytes() == original_bytes
    assert list(sources.iterdir()) == [original]


@pytest.mark.parametrize(
    'payload',
    [
        build_cotahist_record().encode('latin-1') + b'\xff',
        _replace(build_cotahist_record(), 27, 39, 'FROTA NAV€GA').encode(
            'utf-8'
        ),
        _replace(build_cotahist_record(), 27, 39, 'FROTA OCEÂNI').encode(
            'utf-8'
        )
        + b' ',
    ],
    ids=['invalid-utf8', 'not-latin1', 'wrong-width-after-conversion'],
)
def test_wrong_width_requires_lossless_latin1_conversion(
    tmp_path: Path, payload: bytes
) -> None:
    """Malformed width or unrepresentable text still fails before staging."""
    source = tmp_path / 'COTAHIST_A2024.TXT'
    source.write_bytes(
        build_cotahist_header(2024).encode('ascii') + b'\n' + payload + b'\n'
    )
    destination = tmp_path / 'output'

    result = HistoricalQuotesB3().extract(
        path_of_docs=str(tmp_path),
        initial_year=2024,
        last_year=2024,
        destination_path=str(destination),
        verbose=False,
    )

    assert result['success'] is False
    error = result['errors'][source.name]
    assert 'field=record_length' in error
    assert 'Expected exactly 245 bytes' in error
    assert 'line=2' in error
    assert result['output_file'] == ''
    assert not destination.exists()


@pytest.mark.parametrize(
    ('encodings', 'bad_numeric', 'field', 'line_number'),
    [
        (('utf-8', 'latin-1'), False, 'record_encoding', 3),
        (('latin-1', 'utf-8'), False, 'record_encoding', 3),
        (('utf-8', 'utf-8'), True, 'preco_fechamento', 2),
    ],
)
def test_ambiguous_encoding_and_invalid_excluded_quotes_preserve_output(
    tmp_path: Path,
    encodings: tuple[str, str],
    bad_numeric: bool,
    field: str,
    line_number: int,
) -> None:
    """The UTF-8 path rejects mixed inputs and validates filtered markets."""
    quote = _replace(
        build_cotahist_record(market='017'), 27, 39, 'FROTA OCEÂNI'
    )
    first = _replace(quote, 108, 109, 'X') if bad_numeric else quote
    payload = b'\r\n'.join(
        [
            build_cotahist_header(2024).encode('ascii'),
            first.encode(encodings[0]),
            quote.encode(encodings[1]),
            build_cotahist_trailer(2024, 2).encode('ascii'),
        ]
    )
    source = tmp_path / 'COTAHIST_A2024.ZIP'
    write_zip(source, {'COTAHIST_A2024.TXT': payload})
    output = tmp_path / 'previous.parquet'
    output.write_bytes(b'previous output')

    result = HistoricalQuotesB3().extract(
        path_of_docs=str(tmp_path),
        assets_list=['ações'],
        initial_year=2024,
        last_year=2024,
        output_filename='previous',
        verbose=False,
    )

    assert result['success'] is False
    assert f'field={field}' in result['errors'][source.name]
    assert f'line={line_number};' in result['errors'][source.name]
    assert result['output_file'] == ''
    assert output.read_bytes() == b'previous output'
    assert set(tmp_path.iterdir()) == {source, output}


def test_equivalent_layout_with_different_source_bytes_is_a_conflict(
    tmp_path: Path,
) -> None:
    """Two encodings of one quote are still different annual sources."""
    quote = _replace(build_cotahist_record(), 27, 39, 'FROTA OCEÂNI')
    text = '\n'.join(
        [
            build_cotahist_header(2024),
            quote,
            build_cotahist_trailer(2024, 1),
        ]
    )
    name = 'COTAHIST_A2024.TXT'
    (tmp_path / name).write_bytes(text.encode('latin-1'))
    write_zip(tmp_path / 'COTAHIST_A2024.ZIP', {name: text.encode('utf-8')})
    destination = tmp_path / 'output'

    result = HistoricalQuotesB3().extract(
        str(tmp_path),
        initial_year=2024,
        last_year=2024,
        destination_path=str(destination),
        verbose=False,
    )

    assert result['success'] is False
    assert 'conflict' in str(result['errors']).lower()
    assert result['output_file'] == ''
    assert not destination.exists()
