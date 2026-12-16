"""Validate and convert runs of fixed-width quotations with Arrow kernels.

A run holds consecutive 245-byte printable Latin-1 quotations (or lossless
UTF-8 quotations that narrow to that layout) from one source. When every
record satisfies the scalar parser's rules, Arrow kernels build the same
canonical values in bulk. A run with any rejected record returns ``None``
before touching parser metrics, and callers replay it through the scalar
parser so the first diagnostic in line order is unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .....macro_infra.arrow_values import arrow_binary_array, arrow_scalar
from ..integrity import COTAHIST_RECORD_WIDTH, B3RawLine
from ..layout import (
    B3_DECIMAL_PRECISION,
    B3_QUOTATION_LAYOUT,
    B3FieldDefinition,
)
from .columnar_fields import (
    TEXT_KINDS,
    RunFields,
    text_scalar,
    validated_fields,
)
from .parser import CotahistParserB3

if TYPE_CHECKING:
    from pyarrow import Array, RecordBatch, Schema

QUOTE_RUN_LIMIT = 5_000
_PRINTABLE_LATIN1 = bytes(range(0x20, 0x7F)) + bytes(range(0xA0, 0x100))
_RAW_TEXT_KINDS = frozenset({'market_code', 'numeric_code', 'record_type'})


def _columnar_layout(raw_line: B3RawLine) -> tuple[bytes, bool] | None:
    """Return ``(layout_bytes, is_utf8)`` when a line is columnar-eligible."""
    content = raw_line.content
    if not content.startswith(b'01'):
        return None
    if len(content) == COTAHIST_RECORD_WIDTH:
        layout = content
        is_utf8 = False
    else:
        layout = raw_line.layout_bytes
        if len(layout) != COTAHIST_RECORD_WIDTH:
            return None
        is_utf8 = True
    if layout.translate(None, _PRINTABLE_LATIN1):
        return None
    return layout, is_utf8


@dataclass
class QuoteRun:
    """Collect consecutive columnar-eligible quotations from one source."""

    limit: int
    lines: list[B3RawLine] = field(default_factory=list)
    layouts: list[bytes] = field(default_factory=list)
    has_latin1: bool = False
    utf8_quotes: int = 0

    def add(self, raw_line: B3RawLine) -> bool:
        """Append one printable fixed-width quotation from the same source."""
        resolved = _columnar_layout(raw_line)
        if resolved is None:
            return False
        layout, is_utf8 = resolved
        is_latin1 = (not is_utf8) and (not layout.isascii())
        if self._conflicts_with_encoding(is_latin1, is_utf8):
            return False
        if self.lines and not self._same_source(raw_line):
            return False
        self.lines.append(raw_line)
        self.layouts.append(layout)
        if is_latin1:
            self.has_latin1 = True
        elif is_utf8:
            self.utf8_quotes += 1
        return True

    def clear(self) -> None:
        """Release all buffered lines and encoding state."""
        self.lines.clear()
        self.layouts.clear()
        self.has_latin1 = False
        self.utf8_quotes = 0

    def _conflicts_with_encoding(self, is_latin1: bool, is_utf8: bool) -> bool:
        return (is_latin1 and self.utf8_quotes > 0) or (
            is_utf8 and self.has_latin1
        )

    def _same_source(self, raw_line: B3RawLine) -> bool:
        first = self.lines[0].context
        context = raw_line.context
        return (
            context.source_basename == first.source_basename
            and context.zip_member == first.zip_member
        )

    @property
    def has_non_ascii(self) -> bool:
        """Return whether any buffered layout contains non-ASCII bytes."""
        return self.has_latin1 or self.utf8_quotes > 0

    @property
    def full(self) -> bool:
        """Return whether the run reached its record bound."""
        return len(self.lines) >= self.limit


def typed_quote_batch(
    parser: CotahistParserB3,
    run: QuoteRun,
    *,
    target_tpmerc_codes: set[str],
    all_markets: bool,
    source_year: int | None,
    source_sha256: str,
    schema: Schema,
) -> RecordBatch | None:
    """Return selected typed rows, or ``None`` for scalar replay."""
    import pyarrow as pa

    fields = validated_fields(
        run.lines,
        source_year,
        layouts=run.layouts,
        has_non_ascii=run.has_non_ascii,
    )
    if fields is None:
        return None
    arrays = [
        _typed_array(definition, fields, run, source_year, source_sha256)
        for definition in B3_QUOTATION_LAYOUT
    ]
    batch = pa.RecordBatch.from_arrays(arrays, schema=schema)
    mask = _count_and_select(parser, fields, target_tpmerc_codes, all_markets)
    return batch if mask is None else batch.filter(mask)


def canonical_quote_columns(
    parser: CotahistParserB3,
    run: QuoteRun,
    *,
    target_tpmerc_codes: set[str],
    all_markets: bool,
    source_year: int | None,
    source_sha256: str,
) -> tuple[list[Array], str, str] | None:
    """Return selected canonical text columns and the trading date range.

    Text values are derived independently of the typed worker conversion so
    the preflight digest still detects disagreement between the two paths.
    """
    import pyarrow.compute as pc

    fields = validated_fields(
        run.lines,
        source_year,
        layouts=run.layouts,
        has_non_ascii=run.has_non_ascii,
    )
    if fields is None:
        return None
    columns = [
        _canonical_array(definition, fields, run, source_year, source_sha256)
        for definition in B3_QUOTATION_LAYOUT
    ]
    trading = pc.min_max(fields.raw['data_pregao'])
    first, last = trading['min'].as_py(), trading['max'].as_py()
    mask = _count_and_select(parser, fields, target_tpmerc_codes, all_markets)
    if mask is not None:
        columns = [pc.filter(column, mask) for column in columns]
    return columns, first, last


def _typed_array(
    definition: B3FieldDefinition,
    fields: RunFields,
    run: QuoteRun,
    source_year: int | None,
    source_sha256: str,
) -> Array:
    """Build one schema column from validated source slices."""
    import pyarrow as pa
    import pyarrow.compute as pc

    kind = definition.kind
    if kind in {'date', 'optional_date'}:
        return fields.dates[definition.name][1]
    if kind == 'decimal' and definition.scale is not None:
        unscaled = pc.cast(
            pc.cast(fields.raw[definition.name], pa.int64()),
            pa.decimal128(B3_DECIMAL_PRECISION, 0),
        )
        return unscaled.view(
            pa.decimal128(B3_DECIMAL_PRECISION, definition.scale)
        )
    if kind == 'integer':
        return pc.cast(fields.raw[definition.name], pa.int64())
    if kind == 'source_year':
        return pa.repeat(
            arrow_scalar(source_year or 0, pa.int64()), len(run.lines)
        )
    if kind == 'source_line':
        return fields.line_numbers
    return _shared_array(definition, fields, run, source_sha256)


def _canonical_array(
    definition: B3FieldDefinition,
    fields: RunFields,
    run: QuoteRun,
    source_year: int | None,
    source_sha256: str,
) -> Array:
    """Build one canonical digest column with text-domain kernels."""
    import pyarrow as pa
    import pyarrow.compute as pc

    kind = definition.kind
    if kind in {'date', 'optional_date'}:
        return fields.dates[definition.name][0]
    if kind == 'decimal' and definition.scale is not None:
        scale = definition.scale
        padded = pc.utf8_lpad(
            pc.utf8_ltrim(fields.raw[definition.name], characters='0'),
            width=scale + 1,
            padding='0',
        )
        return pc.binary_join_element_wise(
            pc.utf8_slice_codeunits(padded, 0, -scale),
            pc.utf8_slice_codeunits(padded, -scale),
            text_scalar('.'),
        )
    if kind == 'integer':
        return pc.utf8_lpad(
            pc.utf8_ltrim(fields.raw[definition.name], characters='0'),
            width=1,
            padding='0',
        )
    if kind == 'source_year':
        return pa.repeat(text_scalar(str(source_year or 0)), len(run.lines))
    if kind == 'source_line':
        return pc.cast(fields.line_numbers, pa.large_string())
    return _shared_array(definition, fields, run, source_sha256)


def _shared_array(
    definition: B3FieldDefinition,
    fields: RunFields,
    run: QuoteRun,
    source_sha256: str,
) -> Array:
    """Build text and identity columns that both domains store verbatim."""
    import pyarrow as pa
    import pyarrow.compute as pc

    kind = definition.kind
    if kind in TEXT_KINDS and definition.trim:
        return pc.utf8_trim(fields.raw[definition.name], characters=' ')
    if kind in TEXT_KINDS or kind in _RAW_TEXT_KINDS:
        return fields.raw[definition.name]
    if kind == 'original_record':
        return fields.records
    context = run.lines[0].context
    constants = {
        'sha256': source_sha256,
        'source_filename': context.source_basename,
        'source_member': context.zip_member,
    }
    if kind not in constants:
        raise RuntimeError(f'Unsupported B3 conversion kind: {kind}')
    return pa.repeat(text_scalar(constants[kind]), len(run.lines))


def _count_and_select(
    parser: CotahistParserB3,
    fields: RunFields,
    target_tpmerc_codes: set[str],
    all_markets: bool,
) -> Array | None:
    """Apply run counts to the parser and return the selection mask."""
    import pyarrow as pa
    import pyarrow.compute as pc

    markets = fields.raw['tipo_mercado']
    counts = pc.value_counts(markets)
    market_counts = list(
        zip(
            counts.field('values').to_pylist(),
            counts.field('counts').to_pylist(),
            strict=True,
        )
    )
    selected = sum(
        count
        for market, count in market_counts
        if all_markets or market in target_tpmerc_codes
    )
    parser._count_quote_run(market_counts, selected)
    if all_markets:
        return None
    codes = sorted(code.encode('utf-8') for code in target_tpmerc_codes)
    return pc.is_in(
        markets, value_set=arrow_binary_array(codes, pa.large_string())
    )
