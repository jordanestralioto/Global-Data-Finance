"""Buffer-built PyArrow constants match their declared types and values."""

from __future__ import annotations

import pyarrow as pa
import pytest

from globaldatafinance.macro_infra.arrow_values import (
    arrow_binary_array,
    arrow_scalar,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    'value_type',
    [pa.string(), pa.large_string(), pa.binary(), pa.large_binary()],
)
def test_binary_array_preserves_order_empty_values_and_type(
    value_type: pa.DataType,
) -> None:
    """Offsets reproduce each value, including empty and multibyte text."""
    values = ['', 'ação', '€;\n', '']

    built = arrow_binary_array(
        [value.encode() for value in values], value_type
    )

    assert built.type == value_type
    assert built.null_count == 0
    expected = (
        values
        if pa.types.is_string(value_type)
        or pa.types.is_large_string(value_type)
        else [value.encode() for value in values]
    )
    assert built.to_pylist() == expected


def test_binary_array_without_values_is_empty() -> None:
    """No values produce a valid zero-length array."""
    built = arrow_binary_array([], pa.large_string())

    assert len(built) == 0
    assert built.type == pa.large_string()


def test_invalid_utf8_cannot_become_a_string_constant() -> None:
    """Full validation rejects bytes that are not UTF-8 text."""
    with pytest.raises(pa.ArrowInvalid):
        arrow_binary_array([b'\xff'], pa.string())


def test_unsupported_value_types_are_rejected() -> None:
    """Only variable-width text and binary arrays are built."""
    with pytest.raises(TypeError, match='Unsupported Arrow value type'):
        arrow_binary_array([b'x'], pa.binary(1))
    with pytest.raises(TypeError, match='Unsupported Arrow scalar type'):
        arrow_scalar(1, pa.int32())
    with pytest.raises(TypeError, match='Unsupported Arrow scalar type'):
        arrow_scalar(True, pa.int64())


@pytest.mark.parametrize(
    ('value', 'value_type', 'expected'),
    [
        ('01', pa.large_string(), '01'),
        ('ação', pa.string(), 'ação'),
        (b'R', pa.large_binary(), b'R'),
        (b'', pa.binary(), b''),
        (2026, pa.int64(), 2026),
        (-1, pa.int64(), -1),
    ],
)
def test_scalars_keep_value_and_type(
    value: str | bytes | int, value_type: pa.DataType, expected: object
) -> None:
    """Scalars compare equal to the constants they represent."""
    scalar = arrow_scalar(value, value_type)

    assert scalar.type == value_type
    assert scalar.as_py() == expected
