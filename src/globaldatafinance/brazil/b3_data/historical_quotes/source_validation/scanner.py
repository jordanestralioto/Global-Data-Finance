"""Scan source lines and collect independent row summaries."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from ..cotahist_parser import CotahistParserB3
from ..cotahist_parser.columnar import (
    QUOTE_RUN_LIMIT,
    QuoteRun,
    canonical_quote_columns,
)
from ..integrity import COTAHIST_RECORD_WIDTH, B3RawLine
from ..layout import B3_TRADING_DATE_SLICE
from ..row_digest import B3OrderedRowDigest
from ..zip_reader import _OpenedCotahistSource
from .control_records import (
    line_error,
    validate_header,
    validate_trailer,
)

_MIN_INTERRUPTED_RUN = 64


@dataclass
class ScannedDocument:
    """Hold parser metrics and row digests for a scanned source."""

    parser: CotahistParserB3 = field(default_factory=CotahistParserB3)
    rows_digest: B3OrderedRowDigest = field(default_factory=B3OrderedRowDigest)
    content_hash: Any = field(default_factory=hashlib.sha256)
    header: bytes | None = None
    trailer: bytes | None = None
    generation_date: date | None = None
    declared_records: int | None = None
    state: str = 'before_header'
    quote_count: int = 0
    blank_lines: int = 0
    utf8_quotes: int = 0
    has_latin1_quotes: bool = False
    content_bytes: int = 0
    first_date: str | None = None
    last_date: str | None = None


def scan_document(
    source: _OpenedCotahistSource,
    year: int,
    target_tpmerc_codes: set[str],
    all_markets: bool,
    content_sha256: str,
) -> ScannedDocument:
    """Scan one document and accumulate parser and digest results."""
    scanned = ScannedDocument()
    run = QuoteRun(QUOTE_RUN_LIMIT)
    selection = (year, target_tpmerc_codes, all_markets, content_sha256)
    for raw_line in source.iter_raw_lines():
        physical = raw_line.complete_bytes
        scanned.content_hash.update(physical)
        scanned.content_bytes += len(physical)
        if scanned.state == 'quotes' and run.add(raw_line):
            if run.full:
                _scan_run(run, *selection, scanned)
            continue
        _scan_run(
            run,
            *selection,
            scanned,
            interrupted=not raw_line.content.startswith(b'99'),
        )
        if not raw_line.content:
            scanned.blank_lines += 1
            continue
        record = raw_line.layout_bytes
        if len(record) != COTAHIST_RECORD_WIDTH:
            raise line_error(
                raw_line.context,
                'record_length',
                str(len(raw_line.content)),
                f'Expected exactly {COTAHIST_RECORD_WIDTH} bytes '
                'in the Latin-1 layout',
            )
        _scan_record(
            raw_line,
            record,
            year,
            target_tpmerc_codes,
            all_markets,
            content_sha256,
            scanned,
        )
    _scan_run(run, *selection, scanned)
    return scanned


def _scan_run(
    run: QuoteRun,
    year: int,
    target_tpmerc_codes: set[str],
    all_markets: bool,
    content_sha256: str,
    scanned: ScannedDocument,
    *,
    interrupted: bool = False,
) -> None:
    """Digest a validated quotation run or replay it record by record."""
    if not run.lines:
        return
    try:
        if _should_replay_run(run, scanned, interrupted=interrupted):
            result = None
        else:
            result = canonical_quote_columns(
                scanned.parser,
                run,
                target_tpmerc_codes=target_tpmerc_codes,
                all_markets=all_markets,
                source_year=year,
                source_sha256=content_sha256,
            )
        if result is None:
            for raw_line in run.lines:
                _scan_quote(
                    raw_line,
                    raw_line.layout_bytes,
                    year,
                    target_tpmerc_codes,
                    all_markets,
                    content_sha256,
                    scanned,
                )
            return
        columns, first_date, last_date = result
        scanned.rows_digest.update_columns(columns)
        scanned.quote_count += len(run.lines)
        scanned.utf8_quotes += run.utf8_quotes
        if run.has_latin1:
            scanned.has_latin1_quotes = True
        _extend_date_range(scanned, first_date, last_date)
    finally:
        run.clear()


def _should_replay_run(
    run: QuoteRun, scanned: ScannedDocument, *, interrupted: bool
) -> bool:
    """Replay mixed-encoding or tiny interrupted runs through scalar rules."""
    if (run.has_latin1 and scanned.utf8_quotes > 0) or (
        run.utf8_quotes > 0 and scanned.has_latin1_quotes
    ):
        return True
    return interrupted and len(run.lines) < _MIN_INTERRUPTED_RUN


def _extend_date_range(
    scanned: ScannedDocument, first_date: str, last_date: str
) -> None:
    """Widen the observed trading-date range with lexical YYYYMMDD order."""
    scanned.first_date = (
        first_date
        if scanned.first_date is None
        else min(scanned.first_date, first_date)
    )
    scanned.last_date = (
        last_date
        if scanned.last_date is None
        else max(scanned.last_date, last_date)
    )


def _scan_record(
    raw_line: B3RawLine,
    record: bytes,
    year: int,
    target_tpmerc_codes: set[str],
    all_markets: bool,
    content_sha256: str,
    scanned: ScannedDocument,
) -> None:
    record_type = raw_line.content[:2]
    if record_type == b'00':
        _scan_header(raw_line, year, scanned)
    elif record_type == b'01':
        _scan_quote(
            raw_line,
            record,
            year,
            target_tpmerc_codes,
            all_markets,
            content_sha256,
            scanned,
        )
    elif record_type == b'99':
        _scan_trailer(raw_line, year, scanned)
    else:
        raise line_error(
            raw_line.context,
            'record_type',
            record_type.decode('latin-1'),
            'Unsupported non-empty COTAHIST record type',
        )


def _scan_header(
    raw_line: B3RawLine, year: int, scanned: ScannedDocument
) -> None:
    if scanned.state != 'before_header':
        raise line_error(
            raw_line.context,
            'record_type',
            '00',
            'Header is repeated or misplaced',
        )
    scanned.generation_date = validate_header(
        raw_line.content, year, raw_line.context
    )
    scanned.header = raw_line.content
    scanned.state = 'quotes'


def _scan_quote(
    raw_line: B3RawLine,
    record: bytes,
    year: int,
    target_tpmerc_codes: set[str],
    all_markets: bool,
    content_sha256: str,
    scanned: ScannedDocument,
) -> None:
    if scanned.state != 'quotes':
        raise line_error(
            raw_line.context,
            'record_type',
            '01',
            'Quotation is before the header or after the trailer',
        )
    if not record.isascii():
        if len(raw_line.content) != len(record):
            scanned.utf8_quotes += 1
        else:
            scanned.has_latin1_quotes = True
        if scanned.utf8_quotes and scanned.has_latin1_quotes:
            raise line_error(
                raw_line.context,
                'record_encoding',
                str(len(raw_line.content)),
                'Mixed Latin-1 and UTF-8 quotations in one COTAHIST source',
            )
    parsed = scanned.parser._parse_bytes_to_csv_row(
        record,
        target_tpmerc_codes,
        context=raw_line.context,
        all_markets=all_markets,
        source_year=year,
        source_sha256=content_sha256,
    )
    if parsed is not None:
        scanned.rows_digest.update(parsed)
    scanned.quote_count += 1
    trading_date = raw_line.content[B3_TRADING_DATE_SLICE].decode('ascii')
    _extend_date_range(scanned, trading_date, trading_date)


def _scan_trailer(
    raw_line: B3RawLine, year: int, scanned: ScannedDocument
) -> None:
    if scanned.state != 'quotes' or scanned.quote_count == 0:
        raise line_error(
            raw_line.context,
            'record_type',
            '99',
            'Trailer is repeated, misplaced, or has no quotes',
        )
    header = scanned.header
    if header is None:
        raise line_error(
            raw_line.context,
            'record_type',
            '99',
            'Trailer appears before the header',
        )
    scanned.declared_records = validate_trailer(
        raw_line.content,
        year,
        header,
        raw_line.context,
    )
    scanned.trailer = raw_line.content
    scanned.state = 'finished'
