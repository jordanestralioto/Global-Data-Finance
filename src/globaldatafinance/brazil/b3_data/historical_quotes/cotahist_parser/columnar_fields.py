"""Slice and strictly validate the fixed-width fields of a quotation run."""

from __future__ import annotations

from array import array
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import TYPE_CHECKING

from .....macro_infra.arrow_values import arrow_binary_array, arrow_scalar
from ..integrity import COTAHIST_RECORD_WIDTH, B3RawLine
from ..layout import B3_QUOTATION_LAYOUT

if TYPE_CHECKING:
    from pyarrow import Array, Scalar

_DIGIT_KINDS = frozenset(
    {'date', 'market_code', 'numeric_code', 'decimal', 'integer'}
)
TEXT_KINDS = frozenset({'string', 'required_text'})
_SOURCE_FIELDS = tuple(
    definition
    for definition in B3_QUOTATION_LAYOUT
    if definition.start is not None
    and definition.stop is not None
    and definition.kind != 'original_record'
)


@dataclass(frozen=True)
class RunFields:
    """Hold validated source slices and both date representations."""

    records: Array
    raw: dict[str, Array]
    dates: dict[str, tuple[Array, Array]]
    line_numbers: Array


def validated_fields(
    lines: Sequence[B3RawLine],
    source_year: int | None,
    *,
    layouts: Sequence[bytes] | None = None,
    has_non_ascii: bool = False,
) -> RunFields | None:
    """Return converted slices only when every record is valid."""
    import pyarrow as pa

    resolved_layouts = (
        layouts
        if layouts is not None
        else [line.layout_bytes for line in lines]
    )
    count = len(lines)
    records = pa.Array.from_buffers(
        pa.binary(COTAHIST_RECORD_WIDTH),
        count,
        [None, pa.py_buffer(b''.join(resolved_layouts))],
    )
    raw = _extract_raw_fields(records, resolved_layouts, has_non_ascii)
    if raw is None or not _validate_raw_fields(raw):
        return None
    dates = _validated_dates(raw, source_year)
    if dates is None:
        return None
    numbers = array('q', (line.context.physical_line for line in lines))
    line_numbers = pa.Array.from_buffers(
        pa.int64(), count, [None, pa.py_buffer(numbers)]
    )
    return RunFields(records, raw, dates, line_numbers)


def _extract_raw_fields(
    records: Array,
    layouts: Sequence[bytes],
    has_non_ascii: bool,
) -> dict[str, Array] | None:
    """Slice fixed-width fields as UTF-8 strings, transcoding Latin-1 text."""
    import pyarrow as pa
    import pyarrow.compute as pc

    raw: dict[str, Array] = {}
    for definition in _SOURCE_FIELDS:
        sliced = pc.binary_slice(records, definition.start, definition.stop)
        if (
            has_non_ascii
            and definition.kind in TEXT_KINDS
            and definition.start is not None
            and definition.stop is not None
        ):
            raw[definition.name] = _latin1_slice_to_large_string(
                sliced, layouts, definition.start, definition.stop
            )
            continue
        try:
            raw[definition.name] = pc.cast(sliced, pa.large_string())
        except pa.ArrowInvalid:
            return None
    return raw


def _latin1_slice_to_large_string(
    sliced: Array,
    layouts: Sequence[bytes],
    start: int,
    stop: int,
) -> Array:
    """Cast an ASCII slice in C++, or transcode Latin-1 text bytes to UTF-8."""
    import pyarrow as pa
    import pyarrow.compute as pc

    payload = sliced.buffers()[-1]
    if payload is None or bytes(payload).isascii():
        return pc.cast(sliced, pa.large_string())
    encoded = [
        layout[start:stop].decode('latin-1').encode('utf-8')
        for layout in layouts
    ]
    return arrow_binary_array(encoded, pa.large_string())


def _validate_raw_fields(raw: dict[str, Array]) -> bool:
    """Reject runs containing non-decimal digits or blank required text."""
    import pyarrow.compute as pc

    for definition in _SOURCE_FIELDS:
        value = raw[definition.name]
        if definition.kind in _DIGIT_KINDS and not all_true(
            pc.ascii_is_decimal(value)
        ):
            return False
        if definition.kind == 'required_text' and not all_true(
            pc.not_equal(pc.utf8_trim(value, characters=' '), text_scalar(''))
        ):
            return False
    return True


def _validated_dates(
    raw: dict[str, Array], source_year: int | None
) -> dict[str, tuple[Array, Array]] | None:
    """Return ISO text and date32 values for every layout date field."""
    import pyarrow.compute as pc

    dates: dict[str, tuple[Array, Array]] = {}
    for definition in _SOURCE_FIELDS:
        if definition.kind == 'date':
            converted = _required_dates(raw[definition.name])
        elif definition.kind == 'optional_date':
            converted = _optional_dates(raw[definition.name])
        else:
            continue
        if converted is None:
            return None
        dates[definition.name] = converted
    if source_year is not None and not all_true(
        pc.equal(
            pc.utf8_slice_codeunits(raw['data_pregao'], 0, 4),
            text_scalar(f'{source_year:04d}'),
        )
    ):
        return None
    return dates


def _required_dates(raw: Array) -> tuple[Array, Array] | None:
    """Validate eight-digit dates that Python's calendar accepts."""
    import pyarrow.compute as pc

    if not all_true(
        pc.not_equal(raw, text_scalar('00000000'))
    ) or not all_true(
        pc.not_equal(pc.utf8_slice_codeunits(raw, 0, 4), text_scalar('0000'))
    ):
        return None
    return _iso_dates(_iso_text(raw))


def _optional_dates(raw: Array) -> tuple[Array, Array] | None:
    """Treat blank or zero sentinels as null and validate other dates."""
    import pyarrow as pa
    import pyarrow.compute as pc

    value = pc.utf8_trim(raw, characters=' ')
    absent = pc.or_(
        pc.equal(value, text_scalar('')),
        pc.equal(value, text_scalar('00000000')),
    )
    valid = pc.and_(
        pc.and_(
            pc.ascii_is_decimal(value),
            pc.equal(pc.binary_length(value), arrow_scalar(8, pa.int64())),
        ),
        pc.not_equal(
            pc.utf8_slice_codeunits(value, 0, 4), text_scalar('0000')
        ),
    )
    if not all_true(pc.or_(absent, valid)):
        return None
    null_text = pa.nulls(1, pa.large_string())[0]
    return _iso_dates(pc.if_else(absent, null_text, _iso_text(value)))


def _iso_dates(iso: Array) -> tuple[Array, Array] | None:
    """Cast ISO text strictly; Arrow rejects impossible calendar days."""
    import pyarrow as pa
    import pyarrow.compute as pc

    try:
        return iso, pc.cast(iso, pa.date32())
    except pa.ArrowInvalid:
        return None


def _iso_text(value: Array) -> Array:
    """Format eight ASCII digits as ``YYYY-MM-DD``."""
    import pyarrow.compute as pc

    return pc.binary_join_element_wise(
        pc.utf8_slice_codeunits(value, 0, 4),
        pc.utf8_slice_codeunits(value, 4, 6),
        pc.utf8_slice_codeunits(value, 6, 8),
        text_scalar('-'),
    )


def all_true(mask: Array) -> bool:
    """Return whether every value in a non-null boolean array is true."""
    import pyarrow.compute as pc

    return pc.all(mask).as_py() is True


@lru_cache(maxsize=64)
def text_scalar(value: str) -> Scalar:
    """Return a cached large-string constant built without pandas checks."""
    import pyarrow as pa

    return arrow_scalar(value, pa.large_string())
