"""Byte and string parsing share strict validation and selection semantics."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import pytest

from globaldatafinance.brazil.b3_data.historical_quotes import (
    CotahistParserB3,
)
from globaldatafinance.brazil.b3_data.historical_quotes.catalog import (
    resolve_cotahist_sources,
)
from globaldatafinance.brazil.b3_data.historical_quotes.integrity import (
    B3RecordContext,
)
from globaldatafinance.brazil.b3_data.historical_quotes.zip_reader import (
    _raw_line_with_context,
)
from globaldatafinance.macro_exceptions import ExtractionError
from tests.support.builders import build_cotahist_record, write_cotahist_txt


def _variant_line(variant: str) -> str:
    """Build independent input variations without changing parser state."""
    line = build_cotahist_record()
    filtered = build_cotahist_record(market='070')
    return {
        'valid': line,
        'latin1': line[:27] + 'AÇÃO ÁGUA'.ljust(12) + line[39:],
        'invalid_date': line[:2] + '20240230' + line[10:],
        'year': build_cotahist_record(year=2023),
        'filtered': filtered,
        'filtered_corrupt': filtered[:56] + 'X' * 13 + filtered[69:],
        'unknown': build_cotahist_record(market='999'),
        'blank': '',
        'header': '00' + line[2:],
        'trailer': '99' + line[2:],
        'unsupported': '02' + line[2:],
        'width': line[:-1],
        'trailing_cr': line[:-1] + '\r',
    }[variant]


def _reader_layout(line: str) -> bytes:
    """Return the layout that the reader hands to the byte entrypoint."""
    return _raw_line_with_context(
        line.encode('latin-1'), 'COTAHIST_A2024.TXT', '', 2
    ).layout_bytes


@pytest.mark.unit
@pytest.mark.parametrize(
    'variant',
    [
        'valid',
        'latin1',
        'invalid_date',
        'year',
        'filtered',
        'filtered_corrupt',
        'unknown',
        'blank',
        'header',
        'trailer',
        'unsupported',
        'width',
        'trailing_cr',
    ],
)
@pytest.mark.parametrize('terminator', ['', '\n', '\r\n', '\r'])
def test_bytes_and_string_parsers_agree_on_rows_errors_and_metrics(
    variant: str, terminator: str
) -> None:
    """All source fields are checked before filtering on either entrypoint."""
    line = _variant_line(variant) + terminator
    layout = _reader_layout(line)
    text_parser, byte_parser = CotahistParserB3(), CotahistParserB3()
    context = B3RecordContext('COTAHIST_A2024.TXT', '', 2, 2)
    options: dict[str, Any] = {
        'context': context,
        'source_year': 2024,
        'source_sha256': 'a' * 64,
    }
    expected_message: str | None = None
    try:
        expected = text_parser.parse_line_to_csv_row(
            layout.decode('latin-1'), {'010'}, **options
        )
    except ExtractionError as expected_error:
        expected_message = str(expected_error)
    if expected_message is not None:
        with pytest.raises(ExtractionError) as observed:
            byte_parser._parse_bytes_to_csv_row(layout, {'010'}, **options)
        assert str(observed.value) == expected_message
    else:
        actual = byte_parser._parse_bytes_to_csv_row(
            layout, {'010'}, **options
        )
        assert actual == expected
        if actual is not None:
            assert actual[-1] == layout
    assert byte_parser.metrics == text_parser.metrics


@pytest.mark.unit
@pytest.mark.parametrize(
    'terminators', ['\r\n\r\n', '\r\r\n', '\n\r\n', '\n\n', '\r\r']
)
def test_parsers_reject_any_byte_left_after_one_reader_terminator(
    terminators: str,
) -> None:
    """Only the reader removes one terminator; any extra byte fails."""
    line = _variant_line('valid') + terminators
    layout = _reader_layout(line)
    context = B3RecordContext('COTAHIST_A2024.TXT', '', 2, 2)
    options: dict[str, Any] = {'context': context, 'source_year': 2024}

    with pytest.raises(ExtractionError, match='record_length') as text:
        CotahistParserB3().parse_line_to_csv_row(
            layout.decode('latin-1'), {'010'}, **options
        )
    with pytest.raises(ExtractionError, match='record_length') as raw:
        CotahistParserB3()._parse_bytes_to_csv_row(layout, {'010'}, **options)

    assert str(raw.value) == str(text.value)


@pytest.mark.unit
@pytest.mark.parametrize('terminator', ['\r\n', '\n', '\r'])
def test_text_entrypoint_does_not_strip_terminators(terminator: str) -> None:
    """Direct text parsing expects a reader-stripped 245-char layout."""
    line = _variant_line('valid') + terminator
    context = B3RecordContext('COTAHIST_A2024.TXT', '', 2, 2)

    with pytest.raises(ExtractionError, match='record_length'):
        CotahistParserB3().parse_line_to_csv_row(
            line, {'010'}, context=context, source_year=2024
        )


@pytest.mark.integration
@pytest.mark.parametrize('quotes_only', [False, True])
def test_source_date_bounds_include_valid_filtered_quotes(
    tmp_path: Path, quotes_only: bool
) -> None:
    """Final date conversion preserves bounds outside the selected market."""
    records = []
    for day, market in [
        ('20241231', '070'),
        ('20240615', '010'),
        ('20240101', '070'),
    ]:
        record = build_cotahist_record(market=market)
        records.append(record[:2] + day + record[10:])
    path = write_cotahist_txt(tmp_path, year=2024, records=records)
    if quotes_only:
        content = path.read_bytes()
        path.write_bytes(content.replace(b'00000000005', b'00000000003'))
    source = resolve_cotahist_sources(
        tmp_path, target_tpmerc_codes={'010'}, all_markets=False
    ).sources[0]
    assert source.selected_quotes == 1
    assert source.intentional_exclusions == 2
    assert source.first_trading_date == date(2024, 1, 1)
    assert source.last_trading_date == date(2024, 12, 31)
    assert source.trailer_convention == (
        'quotes_only' if quotes_only else 'quotes_and_controls'
    )
