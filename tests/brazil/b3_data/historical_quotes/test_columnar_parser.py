"""Columnar quotation runs agree exactly with the strict scalar parser."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, cast

import pyarrow as pa
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from globaldatafinance.brazil.b3_data.historical_quotes import (
    CotahistParserB3,
    cotahist_parser,
)
from globaldatafinance.brazil.b3_data.historical_quotes.integrity import (
    B3RawLine,
)
from globaldatafinance.brazil.b3_data.historical_quotes.layout import (
    B3_QUOTATION_LAYOUT,
    B3FieldDefinition,
)
from globaldatafinance.brazil.b3_data.historical_quotes.parquet_writer import (
    B3ParquetWriterSession,
    build_b3_schema,
)
from globaldatafinance.brazil.b3_data.historical_quotes.row_digest import (
    B3OrderedRowDigest,
)
from globaldatafinance.brazil.b3_data.historical_quotes.zip_reader import (
    _raw_line_with_context,
)
from globaldatafinance.macro_exceptions import ExtractionError
from tests.support.builders import build_cotahist_record

pytestmark = pytest.mark.unit

_YEAR = 2024
_SHA = 'a' * 64
_SOURCE = 'COTAHIST_A2024.ZIP'
_MEMBER = 'COTAHIST_A2024.TXT'
_PRINTABLE = ''.join(chr(code) for code in range(0x20, 0x7F))
_MUTABLE_FIELDS = tuple(
    definition
    for definition in B3_QUOTATION_LAYOUT
    if definition.start is not None
    and definition.kind not in {'record_type', 'original_record'}
)


@dataclass(frozen=True)
class _Outcome:
    """Scalar reference and both columnar derivations for one run."""

    scalar_error: str | None
    scalar_metrics: cotahist_parser.B3ParserMetrics
    scalar_rows: list[cotahist_parser.CsvRow]
    typed: Any
    text: tuple[list[Any], str, str] | None
    typed_metrics: cotahist_parser.B3ParserMetrics
    text_metrics: cotahist_parser.B3ParserMetrics


def _replace(record: str, start: int, end: int, value: str) -> str:
    """Replace one fixed-width field without changing the record length."""
    assert len(value) <= end - start
    return record[:start] + value.ljust(end - start) + record[end:]


def _field(name: str) -> tuple[int, int]:
    """Return the source offsets of one layout field."""
    definition = next(
        item for item in B3_QUOTATION_LAYOUT if item.name == name
    )
    assert definition.start is not None
    assert definition.stop is not None
    return definition.start, definition.stop


def _lines(
    records: list[str], *, encoding: str = 'latin-1'
) -> list[B3RawLine]:
    """Build reader lines exactly as the bounded source reader does."""
    return [
        _raw_line_with_context(
            record.encode(encoding) + b'\r\n', _SOURCE, _MEMBER, number
        )
        for number, record in enumerate(records, start=2)
    ]


def _compare(
    records: list[str],
    codes: set[str],
    all_markets: bool,
    *,
    encoding: str = 'latin-1',
) -> _Outcome:
    """Run the scalar parser and both columnar paths on the same lines."""
    lines = _lines(records, encoding=encoding)
    scalar = CotahistParserB3()
    rows: list[cotahist_parser.CsvRow] = []
    error = None
    try:
        for line in lines:
            row = scalar._parse_bytes_to_csv_row(
                line.layout_bytes,
                codes,
                context=line.context,
                all_markets=all_markets,
                source_year=_YEAR,
                source_sha256=_SHA,
            )
            if row is not None:
                rows.append(row)
    except ExtractionError as rejected:
        error = str(rejected)
    run = cotahist_parser.columnar.QuoteRun(limit=len(lines))
    admitted = [run.add(line) for line in lines]
    assert all(admitted)
    options: dict[str, Any] = {
        'target_tpmerc_codes': codes,
        'all_markets': all_markets,
        'source_year': _YEAR,
        'source_sha256': _SHA,
    }
    typed_parser, text_parser = CotahistParserB3(), CotahistParserB3()
    typed = cotahist_parser.columnar.typed_quote_batch(
        typed_parser, run, schema=build_b3_schema(), **options
    )
    text = cotahist_parser.columnar.canonical_quote_columns(
        text_parser, run, **options
    )
    return _Outcome(
        error,
        scalar.metrics,
        rows,
        typed,
        text,
        typed_parser.metrics,
        text_parser.metrics,
    )


def _bridge_table(rows: list[cotahist_parser.CsvRow]) -> pa.Table:
    """Convert scalar rows through the production CSV bridge."""
    schema = build_b3_schema()
    if not rows:
        return schema.empty_table()
    batches = B3ParquetWriterSession._csv_rows_to_batches(rows, schema)
    return pa.Table.from_batches(batches, schema=schema).combine_chunks()


def _scalar_digest(rows: list[cotahist_parser.CsvRow]) -> str:
    """Hash scalar canonical rows with the per-row digest."""
    digest = B3OrderedRowDigest()
    for row in rows:
        digest.update(row)
    return digest.hexdigest()


def _columns_digest(columns: list[Any]) -> str:
    """Hash canonical text columns with the Arrow digest."""
    digest = B3OrderedRowDigest()
    digest.update_columns(columns)
    return digest.hexdigest()


def _typed_table(outcome: _Outcome) -> pa.Table:
    """Return the typed columnar rows as a single-chunk table."""
    return pa.Table.from_batches([outcome.typed], schema=build_b3_schema())


_VALID_VARIANTS = (
    ('nome_resumido', 'A,"B"\\C\'D'),
    ('nome_resumido', ' LEAD TRAIL '),
    ('nome_resumido', 'CONSTRUÇÃO'),
    ('nome_resumido', 'FROTA OCEÂNI'),
    ('nome_resumido', '\xa0NBSP\xa0'),
    ('ticker', 'X'),
    ('ticker', 'ABCDEFGHIJKL'),
    ('especificacao_papel', ''),
    ('codigo_isin', ''),
    ('preco_abertura', '0' * 13),
    ('preco_abertura', '9' * 13),
    ('volume_total', '9' * 18),
    ('quantidade_total', '9' * 18),
    ('preco_exercicio_pontos', '0000000000001'),
    ('numero_distribuicao', '000'),
    ('data_vencimento', ''),
    ('data_vencimento', '00000000'),
    ('data_vencimento', '99991231'),
    ('data_vencimento', '00010101'),
    ('data_vencimento', '20240229'),
    ('data_pregao', '20240229'),
    ('data_pregao', '20241231'),
)


@pytest.mark.parametrize(('name', 'value'), _VALID_VARIANTS)
@pytest.mark.parametrize(
    ('codes', 'all_markets'),
    [({'010'}, False), ({'070'}, False), (set(), True)],
)
def test_valid_runs_match_scalar_rows_metrics_and_digests(
    name: str, value: str, codes: set[str], all_markets: bool
) -> None:
    """Accepted runs equal the scalar rows, counts, digest, and date range."""
    start, end = _field(name)
    edge = _replace(build_cotahist_record(year=_YEAR), start, end, value)
    records = [
        build_cotahist_record(year=_YEAR, ticker='VALE3', market='070'),
        edge,
        build_cotahist_record(year=_YEAR, ticker='NEW1', market='999'),
    ]

    outcome = _compare(records, codes, all_markets)

    assert outcome.scalar_error is None
    assert outcome.typed is not None
    assert outcome.text is not None
    assert _typed_table(outcome).equals(_bridge_table(outcome.scalar_rows))
    assert outcome.typed_metrics == outcome.scalar_metrics
    assert outcome.text_metrics == outcome.scalar_metrics
    columns, first, last = outcome.text
    assert _columns_digest(columns) == _scalar_digest(outcome.scalar_rows)
    dates = [record[2:10] for record in records]
    assert (first, last) == (min(dates), max(dates))


_REJECTED_VARIANTS = (
    ('data_pregao', '20240230'),
    ('data_pregao', '00000000'),
    ('data_pregao', '00000115'),
    ('data_pregao', '2024011 '),
    ('data_pregao', '20231231'),
    ('data_pregao', '20241301'),
    ('data_vencimento', '00000101'),
    ('data_vencimento', '20230229'),
    ('data_vencimento', ' 2024123'),
    ('data_vencimento', '0000000'),
    ('data_vencimento', '2024-1-1'),
    ('ticker', ''),
    ('tipo_mercado', '01 '),
    ('indicador_correcao', 'X'),
    ('preco_maximo', '00000000001 2'),
    ('numero_negocios', '    1'),
    ('fator_cotacao', '+000001'),
    ('numero_distribuicao', '00Â'),
)


@pytest.mark.parametrize(('name', 'value'), _REJECTED_VARIANTS)
def test_rejected_runs_leave_metrics_for_the_scalar_diagnostic(
    name: str, value: str
) -> None:
    """A run with one invalid record is replayed by the scalar parser."""
    start, end = _field(name)
    invalid = _replace(build_cotahist_record(year=_YEAR), start, end, value)
    records = [build_cotahist_record(year=_YEAR), invalid]

    outcome = _compare(records, {'010'}, False)

    assert outcome.scalar_error is not None
    assert 'line=3' in outcome.scalar_error
    assert outcome.typed is None
    assert outcome.text is None
    assert outcome.typed_metrics == cotahist_parser.B3ParserMetrics()
    assert outcome.text_metrics == cotahist_parser.B3ParserMetrics()


@st.composite
def _mutated_records(draw: st.DrawFn) -> str:
    """Replace one source field with arbitrary printable ASCII."""
    definition = draw(st.sampled_from(_MUTABLE_FIELDS))
    assert definition.start is not None
    assert definition.stop is not None
    width = definition.stop - definition.start
    alphabet = draw(
        st.sampled_from(['0123456789', '0 ', '0123456789 ', _PRINTABLE])
    )
    value = draw(st.text(alphabet=alphabet, min_size=width, max_size=width))
    market = draw(st.sampled_from(['010', '070', '999']))
    record = build_cotahist_record(year=_YEAR, market=market)
    return _replace(record, definition.start, definition.stop, value)


@settings(max_examples=300, deadline=None)
@given(record=_mutated_records(), all_markets=st.booleans())
def test_columnar_runs_never_accept_what_the_scalar_parser_rejects(
    record: str, all_markets: bool
) -> None:
    """Columnar output exists only when it equals the scalar result."""
    records = [build_cotahist_record(year=_YEAR), record]

    outcome = _compare(records, {'010'}, all_markets)

    assert (outcome.typed is None) == (outcome.text is None)
    if outcome.scalar_error is not None or outcome.typed is None:
        assert outcome.typed is None
        assert outcome.typed_metrics == cotahist_parser.B3ParserMetrics()
        assert outcome.text_metrics == cotahist_parser.B3ParserMetrics()
    else:
        assert outcome.text is not None
        assert _typed_table(outcome).equals(_bridge_table(outcome.scalar_rows))
        assert outcome.typed_metrics == outcome.scalar_metrics
        assert _columns_digest(outcome.text[0]) == _scalar_digest(
            outcome.scalar_rows
        )


@pytest.mark.parametrize(
    ('content', 'admitted'),
    [
        (build_cotahist_record(year=_YEAR).encode('ascii'), True),
        (
            _replace(
                build_cotahist_record(year=_YEAR), 27, 39, 'CONSTRUÇÃO'
            ).encode('latin-1'),
            True,
        ),
        (
            _replace(
                build_cotahist_record(year=_YEAR), 27, 39, 'CONSTRUÇÃO'
            ).encode('utf-8'),
            True,
        ),
        (build_cotahist_record(year=_YEAR).encode('ascii')[:244], False),
        (build_cotahist_record(year=_YEAR, trailing_spaces=1).encode(), False),
        (b'00' + build_cotahist_record(year=_YEAR).encode()[2:], False),
        (build_cotahist_record(year=_YEAR).encode()[:244] + b'\x80', False),
        (build_cotahist_record(year=_YEAR).encode()[:244] + b'\r', False),
        (build_cotahist_record(year=_YEAR).encode()[:244] + b'\t', False),
    ],
)
def test_runs_admit_only_printable_fixed_width_quotations(
    content: bytes, admitted: bool
) -> None:
    """Control bytes, other widths, and controls stay scalar."""
    run = cotahist_parser.columnar.QuoteRun(limit=2)

    accepted = run.add(
        _raw_line_with_context(content + b'\n', _SOURCE, _MEMBER, 2)
    )

    assert accepted is admitted
    assert len(run.lines) == int(admitted)


def test_utf8_quotations_match_scalar_rows_metrics_and_digests() -> None:
    """Lossless UTF-8 quotations convert columnarly with exact parity."""
    accented = _replace(
        build_cotahist_record(year=_YEAR), 27, 39, 'FROTA OCEÂNI'
    )
    records = [build_cotahist_record(year=_YEAR), accented]

    outcome = _compare(records, {'010'}, False, encoding='utf-8')

    assert outcome.scalar_error is None
    assert outcome.typed is not None
    assert outcome.text is not None
    assert _typed_table(outcome).equals(_bridge_table(outcome.scalar_rows))
    assert outcome.typed_metrics == outcome.scalar_metrics
    assert outcome.text_metrics == outcome.scalar_metrics
    assert _columns_digest(outcome.text[0]) == _scalar_digest(
        outcome.scalar_rows
    )


def test_runs_never_mix_latin1_and_utf8_quotations() -> None:
    """Mixing Latin-1 and expanded UTF-8 stops the run for scalar rejection."""
    accented = _replace(
        build_cotahist_record(year=_YEAR), 27, 39, 'CONSTRUÇÃO'
    )
    latin1_line = _raw_line_with_context(
        accented.encode('latin-1') + b'\r\n', _SOURCE, _MEMBER, 2
    )
    utf8_line = _raw_line_with_context(
        accented.encode('utf-8') + b'\r\n', _SOURCE, _MEMBER, 3
    )

    run_latin1_first = cotahist_parser.columnar.QuoteRun(limit=4)
    assert run_latin1_first.add(latin1_line) is True
    assert run_latin1_first.add(utf8_line) is False

    run_utf8_first = cotahist_parser.columnar.QuoteRun(limit=4)
    assert run_utf8_first.add(utf8_line) is True
    assert run_utf8_first.add(latin1_line) is False


def test_runs_keep_one_source_identity() -> None:
    """A line from another member starts a separate run for provenance."""
    record = build_cotahist_record(year=_YEAR).encode('ascii') + b'\r\n'
    run = cotahist_parser.columnar.QuoteRun(limit=3)

    first = run.add(_raw_line_with_context(record, _SOURCE, _MEMBER, 2))
    other = run.add(_raw_line_with_context(record, _SOURCE, 'OTHER.TXT', 3))

    assert (first, other) == (True, False)
    assert not run.full


@pytest.mark.parametrize('typed', [False, True], ids=['preflight', 'worker'])
def test_unsupported_layout_kinds_stop_the_run_before_counting(
    monkeypatch: pytest.MonkeyPatch, typed: bool
) -> None:
    """A layout column without a columnar conversion is never omitted."""
    mystery = B3FieldDefinition(name='mystery', kind=cast(Any, 'mystery'))
    monkeypatch.setattr(
        cotahist_parser.columnar,
        'B3_QUOTATION_LAYOUT',
        (*B3_QUOTATION_LAYOUT, mystery),
    )
    run = cotahist_parser.columnar.QuoteRun(limit=1)
    run.add(_lines([build_cotahist_record(year=_YEAR)])[0])
    parser = CotahistParserB3()
    options: dict[str, Any] = {
        'target_tpmerc_codes': {'010'},
        'all_markets': False,
        'source_year': _YEAR,
        'source_sha256': _SHA,
    }

    def convert_run() -> object:
        if typed:
            return cotahist_parser.columnar.typed_quote_batch(
                parser, run, schema=build_b3_schema(), **options
            )
        return cotahist_parser.columnar.canonical_quote_columns(
            parser, run, **options
        )

    with pytest.raises(RuntimeError, match='conversion kind: mystery'):
        convert_run()

    assert parser.metrics.raw_quotes == 0


def test_every_numeric_slice_fits_the_int64_cast() -> None:
    """The widest integer or decimal slice cannot overflow int64."""
    widths = [
        definition.stop - definition.start
        for definition in B3_QUOTATION_LAYOUT
        if definition.kind in {'decimal', 'integer'}
        and definition.start is not None
        and definition.stop is not None
    ]

    assert int('9' * max(widths)) <= 2**63 - 1
