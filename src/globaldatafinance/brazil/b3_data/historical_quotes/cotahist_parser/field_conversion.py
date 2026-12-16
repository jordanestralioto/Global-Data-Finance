"""Convert canonical B3 quotation fields into normalized scalar rows."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from functools import partial

from .....macro_exceptions import ExtractionError
from ..integrity import B3RecordContext
from ..layout import (
    B3_DECIMAL_PRECISION,
    B3_QUOTATION_LAYOUT,
    B3FieldDefinition,
)

CsvValue = str | bytes | None
CsvRow = tuple[CsvValue, ...]
FieldNormalizer = Callable[[str, B3RecordContext], CsvValue]

MAX_INT64_TEXT = str(2**63 - 1)
_PROVENANCE_KINDS = frozenset(
    {
        'sha256',
        'source_filename',
        'source_member',
        'source_year',
        'source_line',
        'original_record',
    }
)


def canonical_row(
    line: str,
    original_record: bytes,
    context: B3RecordContext,
    source_year: int | None,
    source_sha256: str,
) -> CsvRow:
    """Apply the layout-derived scalar conversion plan in canonical order."""
    values: list[CsvValue] = []
    for definition, source_slice, normalizer in FIELD_PLAN:
        value = (
            provenance_value(
                definition,
                context,
                source_year,
                source_sha256,
                original_record,
            )
            if normalizer is None
            else normalizer(line[source_slice], context)
        )
        values.append(value)
    return tuple(values)


def provenance_value(
    definition: B3FieldDefinition,
    context: B3RecordContext,
    source_year: int | None,
    source_sha256: str,
    original_record: bytes,
) -> CsvValue:
    """Return the validated source identity for one provenance field."""
    if definition.kind == 'sha256':
        return source_sha256
    if definition.kind == 'source_filename':
        return context.source_basename
    if definition.kind == 'source_member':
        return context.zip_member
    if definition.kind == 'source_year':
        return str(source_year or 0)
    if definition.kind == 'source_line':
        return str(context.physical_line)
    if definition.kind == 'original_record':
        return original_record
    raise RuntimeError(f'Unsupported B3 provenance kind: {definition.kind}')


def normalize_numeric_code(
    definition: B3FieldDefinition,
    raw_value: str,
    context: B3RecordContext,
) -> str:
    """Validate digit codes while preserving their source representation."""
    if not is_ascii_digits(raw_value) or (
        definition.kind == 'market_code' and len(raw_value) != 3
    ):
        cause = (
            'TPMERC must contain exactly three ASCII digits'
            if definition.kind == 'market_code'
            else 'Numeric code must contain ASCII digits'
        )
        raise field_error(context, definition.name, raw_value, cause)
    return raw_value


def field_error(
    context: B3RecordContext | None,
    field_name: str,
    raw_value: str,
    cause: Exception | str,
) -> ExtractionError:
    """Build field context only for a rejected value."""
    if context is None:
        context = B3RecordContext('<memory>', '', 0, 0)
    return context.with_field(field_name, raw_value).extraction_error(cause)


def normalize_required_date(
    raw_value: str,
    context: B3RecordContext | None = None,
    *,
    field_name: str = 'data_pregao',
) -> str:
    """Validate a required date and return ISO format."""
    value = raw_value.strip(' ')
    try:
        parsed = None if value == '00000000' else parse_yyyymmdd_date(value)
    except ValueError as error:
        raise field_error(context, field_name, raw_value, error) from error
    if parsed is None:
        raise field_error(
            context,
            field_name,
            raw_value,
            'Required date is invalid or empty',
        )
    return f'{value[:4]}-{value[4:6]}-{value[6:]}'


def normalize_optional_date(
    raw_value: str,
    context: B3RecordContext | None = None,
    *,
    field_name: str = 'data_vencimento',
) -> str | None:
    """Accept only blank or zero sentinels as absent expiration dates."""
    value = raw_value.strip(' ')
    if not value or value == '00000000':
        return None
    try:
        parsed = parse_yyyymmdd_date(value)
    except ValueError as error:
        raise field_error(context, field_name, raw_value, error) from error
    if parsed is None:
        raise field_error(
            context,
            field_name,
            raw_value,
            'Optional date is invalid',
        )
    return f'{value[:4]}-{value[4:6]}-{value[6:]}'


def normalize_decimal(
    raw_value: str,
    scale: int,
    context: B3RecordContext | None = None,
    *,
    field_name: str = 'decimal',
) -> str:
    """Normalize an implied-decimal source field without floating point."""
    value = raw_value
    if not value or not is_ascii_digits(value):
        raise field_error(
            context,
            field_name,
            raw_value,
            'Required implied-decimal field is empty or non-numeric',
        )
    max_integer_digits = B3_DECIMAL_PRECISION - scale
    normalized = value.lstrip('0') or '0'
    if len(normalized) > max_integer_digits:
        raise field_error(
            context,
            field_name,
            raw_value,
            f'Value exceeds decimal128({B3_DECIMAL_PRECISION}, {scale})',
        )
    padded = normalized.zfill(scale + 1)
    return f'{padded[:-scale]}.{padded[-scale:]}'


def normalize_int(
    raw_value: str,
    context: B3RecordContext | None = None,
    *,
    field_name: str = 'integer',
) -> str:
    """Validate an int64 field without parsing invalid input first."""
    value = raw_value
    if not value or not is_ascii_digits(value):
        raise field_error(
            context,
            field_name,
            raw_value,
            'Required integer is empty or non-numeric',
        )
    normalized = value.lstrip('0') or '0'
    if len(normalized) > len(MAX_INT64_TEXT) or (
        len(normalized) == len(MAX_INT64_TEXT) and normalized > MAX_INT64_TEXT
    ):
        raise field_error(
            context, field_name, raw_value, 'Integer exceeds int64'
        )
    return normalized


def normalize_required_text(
    raw_value: str,
    context: B3RecordContext | None = None,
    *,
    field_name: str,
) -> str:
    """Strip a required text field while rejecting an empty value."""
    value = raw_value.strip(' ')
    if not value:
        raise field_error(
            context,
            field_name,
            raw_value,
            'Required text field is empty',
        )
    return value


def is_ascii_digits(value: str) -> bool:
    """Accept only decimal ASCII digits in fixed-width numeric fields."""
    return value.isascii() and value.isdecimal()


def parse_yyyymmdd_date(value: str) -> date | None:
    """Parse a calendar date written as eight ASCII digits.

    Returns:
        The parsed date, or ``None`` when ``value`` is not eight ASCII digits.

    Raises:
        ValueError: If the digits do not form a valid calendar date.
    """
    if len(value) != 8 or not is_ascii_digits(value):
        return None
    return date(int(value[:4]), int(value[4:6]), int(value[6:]))


def _string_value(
    raw_value: str, _context: B3RecordContext, *, trim: bool
) -> str:
    return raw_value.strip(' ') if trim else raw_value


def _decimal_value(
    raw_value: str,
    context: B3RecordContext,
    *,
    scale: int,
    field_name: str,
) -> str:
    return normalize_decimal(raw_value, scale, context, field_name=field_name)


def _field_normalizer(
    definition: B3FieldDefinition,
) -> FieldNormalizer | None:
    """Bind source-owned scalar rules once instead of dispatching per value."""
    if definition.kind in _PROVENANCE_KINDS:
        return None
    if definition.start is None or definition.stop is None:
        raise RuntimeError(f'Missing source offsets for {definition.name}')
    if definition.kind == 'decimal':
        if definition.scale is None:
            raise RuntimeError(f'Missing decimal scale for {definition.name}')
        return partial(
            _decimal_value, scale=definition.scale, field_name=definition.name
        )
    if definition.kind in {'market_code', 'numeric_code'}:
        return partial(normalize_numeric_code, definition)
    if definition.kind in {'string', 'record_type'}:
        return partial(
            _string_value,
            trim=definition.trim and definition.kind != 'record_type',
        )
    normalizers = {
        'date': normalize_required_date,
        'optional_date': normalize_optional_date,
        'integer': normalize_int,
        'required_text': normalize_required_text,
    }
    normalizer = normalizers.get(definition.kind)
    if normalizer is None:
        raise RuntimeError(
            f'Unsupported B3 conversion kind: {definition.kind}'
        )
    return partial(normalizer, field_name=definition.name)


FIELD_PLAN = tuple(
    (
        definition,
        slice(definition.start, definition.stop),
        _field_normalizer(definition),
    )
    for definition in B3_QUOTATION_LAYOUT
)
