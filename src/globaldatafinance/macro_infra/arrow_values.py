"""Build constant PyArrow values without PyArrow's pandas detection.

PyArrow's Python-object conversions, including ``pa.array``, ``pa.scalar``
and Python scalars passed to compute kernels, import pandas whenever NumPy is
installed. These builders assemble the same values from raw buffers instead.
"""

from __future__ import annotations

from array import array
from collections.abc import Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pyarrow import Array, DataType, Scalar


def arrow_binary_array(values: Sequence[bytes], value_type: DataType) -> Array:
    """Return non-null string or binary values backed by offset buffers.

    String types require UTF-8 encoded values; the array is fully validated.
    """
    import pyarrow as pa

    large = pa.types.is_large_string(value_type) or pa.types.is_large_binary(
        value_type
    )
    supported = large or (
        pa.types.is_string(value_type) or pa.types.is_binary(value_type)
    )
    if not supported:
        raise TypeError(f'Unsupported Arrow value type: {value_type}')
    positions = array('q' if large else 'i', [0])
    total = 0
    for value in values:
        total += len(value)
        positions.append(total)
    built = pa.Array.from_buffers(
        value_type,
        len(values),
        [None, pa.py_buffer(positions), pa.py_buffer(b''.join(values))],
    )
    built.validate(full=True)
    return built


def arrow_scalar(value: str | bytes | int, value_type: DataType) -> Scalar:
    """Return one non-null text, binary, or int64 scalar; never a bool."""
    import pyarrow as pa

    if (
        pa.types.is_int64(value_type)
        and isinstance(value, int)
        and not isinstance(value, bool)
    ):
        values = pa.Array.from_buffers(
            value_type, 1, [None, pa.py_buffer(array('q', [value]))]
        )
        return values[0]
    if isinstance(value, int):
        raise TypeError(f'Unsupported Arrow scalar type: {value_type}')
    encoded = value.encode('utf-8') if isinstance(value, str) else value
    return arrow_binary_array([encoded], value_type)[0]
