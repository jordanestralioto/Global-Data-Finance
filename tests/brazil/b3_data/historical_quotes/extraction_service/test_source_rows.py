"""Selected worker rows keep source order and exact bounded chunks."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Concatenate, NoReturn

import pyarrow as pa
import pytest

from globaldatafinance.brazil.b3_data.historical_quotes import (
    CotahistParserB3,
    cotahist_parser,
    extraction_service,
)
from globaldatafinance.brazil.b3_data.historical_quotes.integrity import (
    B3RecordContext,
)
from globaldatafinance.brazil.b3_data.historical_quotes.parquet_writer import (
    build_b3_schema,
)
from globaldatafinance.brazil.b3_data.historical_quotes.zip_reader import (
    _raw_line_with_context,
)
from globaldatafinance.macro_exceptions import ExtractionError
from tests.support.builders import build_cotahist_record

pytestmark = pytest.mark.unit

_SOURCE = 'COTAHIST_A2024.TXT'


def _quote(
    ticker: str, *, market: str = '010', name: str = 'PETROBRAS'
) -> str:
    """Build one 2024 quote with a chosen ticker, market, and short name."""
    record = build_cotahist_record(ticker=ticker, market=market)
    return record[:27] + name.ljust(12) + record[39:]


def _rows(
    parser: CotahistParserB3 | None = None, *, limit: int = 3
) -> extraction_service.zip_processor.source_rows.SourceRows:
    """Bind one source-local row buffer with a small record bound."""
    return extraction_service.zip_processor.source_rows.SourceRows(
        parser or CotahistParserB3(),
        limit=limit,
        schema=build_b3_schema(),
        target_tpmerc_codes={'010'},
        all_markets=False,
        source_year=2024,
        source_sha256='a' * 64,
    )


def _observe_runs[**P, R](
    convert: Callable[
        Concatenate[CotahistParserB3, cotahist_parser.columnar.QuoteRun, P], R
    ],
    observe: Callable[[cotahist_parser.columnar.QuoteRun], object],
) -> Callable[
    Concatenate[CotahistParserB3, cotahist_parser.columnar.QuoteRun, P], R
]:
    """Show each run to ``observe`` before the real converter consumes it."""

    def observed(
        parser: CotahistParserB3,
        run: cotahist_parser.columnar.QuoteRun,
        /,
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> R:
        observe(run)
        return convert(parser, run, *args, **kwargs)

    return observed


def _observe_calls[**P, R](
    target: Callable[P, R], observe: Callable[[], object]
) -> Callable[P, R]:
    """Notify ``observe`` of each call before delegating to ``target``."""

    def observed(*args: P.args, **kwargs: P.kwargs) -> R:
        observe()
        return target(*args, **kwargs)

    return observed


def _consume(
    rows: extraction_service.zip_processor.source_rows.SourceRows,
    records: list[str],
) -> list[pa.RecordBatch]:
    """Feed physical lines in order and collect every released batch."""
    batches: list[pa.RecordBatch] = []
    for number, record in enumerate(records, start=2):
        raw = _raw_line_with_context(
            record.encode('latin-1') + b'\r\n', _SOURCE, '', number
        )
        batches.extend(rows.add(raw))
    batches.extend(rows.finish())
    return batches


def test_mixed_columnar_and_scalar_rows_keep_order_in_exact_chunks() -> None:
    """Latin-1, scalar fallback, and filtered lines keep exact chunk bounds."""
    records = [
        _quote('A1'),
        _quote('A2'),
        _quote('L1', name='CONSTRUÇÃO'),
        _quote('F1', market='070'),
        _quote('A3'),
        _quote('T1', name='A\tB'),
        _quote('L2', name='AÇÃO'),
        _quote('A5'),
    ]

    batches = _consume(_rows(), records)

    assert [batch.num_rows for batch in batches] == [3, 3, 1]
    tickers = pa.Table.from_batches(batches)['ticker'].to_pylist()
    assert tickers == ['A1', 'A2', 'L1', 'A3', 'T1', 'L2', 'A5']
    lines = pa.Table.from_batches(batches)['linha_origem'].to_pylist()
    assert lines == [2, 3, 4, 6, 7, 8, 9]


def test_rejected_run_is_replayed_with_the_scalar_diagnostic() -> None:
    """The first invalid record keeps its scalar line and field context."""
    invalid = _quote('B1')
    invalid = invalid[:2] + '20240230' + invalid[10:]
    rows = _rows(limit=10)

    with pytest.raises(ExtractionError) as raised:
        _consume(rows, [_quote('A1'), invalid, _quote('A2')])

    assert 'line=3; field=data_pregao' in str(raised.value)
    assert rows._parser.metrics.raw_quotes == 2


@pytest.mark.parametrize('ending', [b'\r\r\n', b'\r\r'])
@pytest.mark.parametrize('subclass', [False, True], ids=['base', 'subclass'])
def test_a_carriage_return_left_by_the_reader_fails_the_width(
    ending: bytes, subclass: bool
) -> None:
    """Only the reader removes a terminator, as in the preflight."""

    class SubParser(CotahistParserB3):
        """Exercise the subclass delegation path without changing rules."""

    raw = _raw_line_with_context(
        _quote('A1').encode('latin-1') + ending, _SOURCE, '', 2
    )
    rows = _rows(SubParser() if subclass else None)

    with pytest.raises(ExtractionError) as raised:
        rows.add(raw)

    assert "line=2; field=record_length; value='246'" in str(raised.value)


def test_parser_subclass_keeps_its_own_scalar_contract() -> None:
    """A customized parser never has its rows replaced by columnar values."""

    class RenamingParser(CotahistParserB3):
        def parse_line_to_csv_row(
            self,
            line: str,
            target_tpmerc_codes: set[str],
            context: B3RecordContext | None = None,
            *,
            all_markets: bool = False,
            source_year: int | None = None,
            source_sha256: str = '',
        ) -> cotahist_parser.CsvRow | None:
            row = super().parse_line_to_csv_row(
                line,
                target_tpmerc_codes,
                context,
                all_markets=all_markets,
                source_year=source_year,
                source_sha256=source_sha256,
            )
            return None if row is None else (*row[:2], 'RENAMED', *row[3:])

    batches = _consume(_rows(RenamingParser()), [_quote('A1'), _quote('A2')])

    tickers = pa.Table.from_batches(batches)['ticker'].to_pylist()
    assert tickers == ['RENAMED', 'RENAMED']


def test_conversion_failure_releases_every_buffer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed conversion drops in-flight rows; clear drops the rest."""

    def fail(*_args: object, **_kwargs: object) -> NoReturn:
        raise RuntimeError('injected conversion failure')

    monkeypatch.setattr(
        extraction_service.zip_processor.source_rows.B3ParquetWriterSession,
        '_csv_rows_to_batches',
        staticmethod(fail),
    )
    rows = _rows(limit=2)
    records = [_quote('A1'), _quote('T1', name='A\tB'), _quote('A2')]

    with pytest.raises(RuntimeError, match='injected conversion failure'):
        _consume(rows, records)

    assert rows._rows == []
    assert rows._run is not None
    assert rows._run.lines == []
    assert rows._pending_rows == 1
    rows.clear()
    assert rows._pending == []
    assert rows._pending_rows == 0


def test_latin1_quotations_stay_in_one_columnar_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Frequent Latin-1 accents do not fragment columnar conversion runs."""
    columnar_sizes: list[int] = []
    scalar_calls = 0
    source_rows = extraction_service.zip_processor.source_rows
    convert = source_rows.typed_quote_batch
    bridge = source_rows.B3ParquetWriterSession._csv_rows_to_batches

    def count_scalar() -> None:
        nonlocal scalar_calls
        scalar_calls += 1

    monkeypatch.setattr(
        source_rows,
        'typed_quote_batch',
        _observe_runs(
            convert, lambda run: columnar_sizes.append(len(run.lines))
        ),
    )
    monkeypatch.setattr(
        source_rows.B3ParquetWriterSession,
        '_csv_rows_to_batches',
        staticmethod(_observe_calls(bridge, count_scalar)),
    )
    records = [
        _quote(
            f'T{index:03d}',
            name='CONSTRUÇÃO' if index % 5 == 0 else 'PETROBRAS',
        )
        for index in range(200)
    ]

    batches = _consume(_rows(limit=200), records)

    assert columnar_sizes == [200]
    assert scalar_calls == 0
    table = pa.Table.from_batches(batches)
    assert table.num_rows == 200
    assert table['nome_resumido'].to_pylist()[:6] == [
        'CONSTRUÇÃO',
        'PETROBRAS',
        'PETROBRAS',
        'PETROBRAS',
        'PETROBRAS',
        'CONSTRUÇÃO',
    ]


def test_frequent_scalar_interruptions_keep_fallback_rows_batched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Short runs before control lines stay scalar instead of thrashing."""
    columnar_calls = 0
    bridge_sizes: list[int] = []
    source_rows = extraction_service.zip_processor.source_rows
    convert = source_rows.typed_quote_batch
    bridge = source_rows.B3ParquetWriterSession._csv_rows_to_batches

    def count_columnar() -> None:
        nonlocal columnar_calls
        columnar_calls += 1

    def count_bridge(
        rows: Iterable[Iterable[str | bytes | None]], schema: pa.Schema
    ) -> list[pa.RecordBatch]:
        row_list = list(rows)
        bridge_sizes.append(len(row_list))
        return bridge(row_list, schema)

    monkeypatch.setattr(
        source_rows,
        'typed_quote_batch',
        _observe_calls(convert, count_columnar),
    )
    monkeypatch.setattr(
        source_rows.B3ParquetWriterSession,
        '_csv_rows_to_batches',
        staticmethod(count_bridge),
    )
    records = [
        _quote(
            f'T{index:03d}',
            name='A\tB' if index % 5 == 0 else 'PETROBRAS',
        )
        for index in range(200)
    ]

    batches = _consume(_rows(limit=200), records)

    assert columnar_calls == 0
    assert bridge_sizes == [200]
    table = pa.Table.from_batches(batches)
    assert table['ticker'].to_pylist() == [f'T{i:03d}' for i in range(200)]


def test_runs_stay_bounded_while_chunks_keep_the_record_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Conversion runs never grow with the writer chunk size."""
    sizes: list[int] = []
    convert = extraction_service.zip_processor.source_rows.typed_quote_batch

    monkeypatch.setattr(
        extraction_service.zip_processor.source_rows, 'QUOTE_RUN_LIMIT', 2
    )
    monkeypatch.setattr(
        extraction_service.zip_processor.source_rows,
        'typed_quote_batch',
        _observe_runs(convert, lambda run: sizes.append(len(run.lines))),
    )
    records = [_quote(f'A{index}') for index in range(7)]

    batches = _consume(_rows(limit=5), records)

    assert sizes == [2, 2, 2, 1]
    assert [batch.num_rows for batch in batches] == [5, 2]
    tickers = pa.Table.from_batches(batches)['ticker'].to_pylist()
    assert tickers == [f'A{index}' for index in range(7)]


@pytest.mark.parametrize('limit', [0, -1])
def test_a_chunk_bound_below_one_row_is_rejected(limit: int) -> None:
    """A non-positive bound fails at once instead of emitting empty chunks."""
    with pytest.raises(ValueError, match='limit must be positive'):
        _rows(limit=limit)
