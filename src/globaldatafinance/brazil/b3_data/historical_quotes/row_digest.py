"""Canonical ordered digest for B3 logical quotation rows."""

from __future__ import annotations

import base64
import hashlib
from array import array
from collections.abc import Sequence
from functools import lru_cache
from typing import TYPE_CHECKING, Protocol

from ....macro_infra.arrow_values import arrow_binary_array, arrow_scalar
from .layout import B3_FIELD_NAMES, B3_LAYOUT_VERSION

if TYPE_CHECKING:
    from pyarrow import Array, DataType, Scalar

_PREFIX_LIMIT = 512
DIGEST_SEGMENT_ROWS = 5_000


def _frame_prefix(kind: bytes, size: int) -> bytes:
    """Return a type tag followed by a 64-bit big-endian payload length."""
    return kind + size.to_bytes(8, 'big')


_STRING_PREFIXES = tuple(
    _frame_prefix(b'S', length) for length in range(_PREFIX_LIMIT)
)
_BINARY_PREFIXES = tuple(
    _frame_prefix(b'B', length) for length in range(_PREFIX_LIMIT)
)


class _HashDigest(Protocol):
    """Minimal digest surface used for testable canonical framing."""

    def update(self, data: bytes | memoryview, /) -> None: ...

    def hexdigest(self) -> str: ...


class B3OrderedRowDigest:
    """Hash schema-ordered values with explicit types and length framing."""

    def __init__(self) -> None:
        """Initialize a SHA-256 stream with the versioned logical layout."""
        self._digest: _HashDigest = hashlib.sha256()
        self._digest.update(b'GLOBALDATAFINANCE-B3-ROW-DIGEST\x00')
        self._digest.update(B3_LAYOUT_VERSION.to_bytes(4, 'big'))
        self._digest.update(len(B3_FIELD_NAMES).to_bytes(2, 'big'))
        for name in B3_FIELD_NAMES:
            _update_frame(self._digest, b'N', name.encode('utf-8'))
        self.rows = 0

    def update(self, row: Sequence[str | bytes | None]) -> None:
        """Append one row while preserving order and duplicate occurrences."""
        if len(row) != len(B3_FIELD_NAMES):
            raise ValueError(
                f'B3 digest row width must be {len(B3_FIELD_NAMES)}'
            )
        frames = [b'R']
        for value in row:
            if value is None:
                frames.append(b'Z')
            else:
                kind, payload, prefixes = (
                    (b'B', base64.b64encode(value), _BINARY_PREFIXES)
                    if isinstance(value, bytes)
                    else (b'S', value.encode('utf-8'), _STRING_PREFIXES)
                )
                size = len(payload)
                prefix = (
                    prefixes[size]
                    if size < _PREFIX_LIMIT
                    else _frame_prefix(kind, size)
                )
                frames.extend((prefix, payload))
        self._digest.update(b''.join(frames))
        self.rows += 1

    def update_columns(self, columns: Sequence[Array]) -> None:
        """Append a bounded Arrow segment with exact canonical row framing."""
        if len(columns) != len(B3_FIELD_NAMES):
            raise ValueError(
                f'B3 digest row width must be {len(B3_FIELD_NAMES)}'
            )
        row_count = len(columns[0])
        if any(len(column) != row_count for column in columns):
            raise ValueError('B3 digest columns must have equal row counts')
        for column in columns:
            _digest_value_kind(column.type)
        for offset in range(0, row_count, DIGEST_SEGMENT_ROWS):
            self._digest.update(
                _framed_rows(
                    [
                        column.slice(offset, DIGEST_SEGMENT_ROWS)
                        for column in columns
                    ]
                )
            )
        self.rows += row_count

    def hexdigest(self) -> str:
        """Return the current lowercase SHA-256 digest."""
        return self._digest.hexdigest()


def _update_frame(digest: _HashDigest, kind: bytes, value: bytes) -> None:
    """Hash one typed payload with an unambiguous 64-bit byte length."""
    digest.update(_frame_prefix(kind, len(value)))
    digest.update(value)


def _framed_rows(columns: Sequence[Array]) -> memoryview:
    """Join one bounded segment of framed columns into row-ordered bytes."""
    import pyarrow as pa
    import pyarrow.compute as pc

    row_marker, empty, _ = _frame_scalars()
    rows = pc.binary_join_element_wise(
        row_marker,
        *(_frame_arrow_column(column) for column in columns),
        empty,
    )
    _, offsets, payload = rows.buffers()
    positions = pa.Array.from_buffers(
        pa.int64(), len(rows) + 1, [None, offsets], offset=rows.offset
    )
    start, end = positions[0].as_py(), positions[-1].as_py()
    return memoryview(payload)[start:end]


def _digest_value_kind(kind: DataType) -> bool:
    """Return whether a supported canonical column is framed as binary."""
    import pyarrow as pa

    if (
        pa.types.is_binary(kind)
        or pa.types.is_large_binary(kind)
        or pa.types.is_fixed_size_binary(kind)
    ):
        return True
    if pa.types.is_string(kind) or pa.types.is_large_string(kind):
        return False
    raise TypeError(f'Unsupported canonical B3 digest column type: {kind}')


@lru_cache(maxsize=1)
def _frame_scalars() -> tuple[Scalar, Scalar, Scalar]:
    """Return the row marker, empty separator, and null frame as scalars."""
    import pyarrow as pa

    return (
        arrow_scalar(b'R', pa.large_binary()),
        arrow_scalar(b'', pa.large_binary()),
        arrow_scalar(b'Z', pa.large_binary()),
    )


@lru_cache(maxsize=2)
def _arrow_prefixes(binary: bool) -> Array:
    """Build immutable constant header arrays independently of data values."""
    import pyarrow as pa

    return arrow_binary_array(
        _BINARY_PREFIXES if binary else _STRING_PREFIXES, pa.large_binary()
    )


def _frame_arrow_column(column: Array) -> Array:
    """Frame canonical values with native joins and explicit null markers."""
    import pyarrow as pa
    import pyarrow.compute as pc

    kind = column.type
    binary = _digest_value_kind(kind)
    if pa.types.is_fixed_size_binary(kind) and column.null_count == 0:
        values = _base64_fixed_width(column)
    elif binary:
        values = arrow_binary_array(
            [
                base64.b64encode(value) if value is not None else b''
                for value in column.to_pylist()
            ],
            pa.large_binary(),
        )
        if column.null_count:
            values = pc.if_else(
                pc.is_valid(column), values, pa.nulls(1, pa.large_binary())[0]
            )
    else:
        values = pc.cast(column, pa.large_binary(), safe=True)
    lengths = pc.binary_length(values)
    maximum = pc.max(lengths).as_py()
    if maximum is None or maximum < _PREFIX_LIMIT:
        prefixes = pc.take(_arrow_prefixes(binary), lengths)
    else:
        tag = b'B' if binary else b'S'
        prefixes = arrow_binary_array(
            [_frame_prefix(tag, size or 0) for size in lengths.to_pylist()],
            pa.large_binary(),
        )
    _, empty, null_frame = _frame_scalars()
    framed = pc.binary_join_element_wise(prefixes, values, empty)
    return pc.fill_null(framed, null_frame)


def _base64_fixed_width(column: Array) -> Array:
    """Encode equal-width binary values into equal-width Base64 values."""
    import pyarrow as pa

    data = memoryview(column.buffers()[1])
    width = column.type.byte_width
    start = column.offset * width
    encoded = b''.join(
        base64.b64encode(data[offset : offset + width])
        for offset in range(start, start + len(column) * width, width)
    )
    encoded_width = 4 * ((width + 2) // 3)
    positions = array(
        'q', range(0, (len(column) + 1) * encoded_width, encoded_width)
    )
    return pa.Array.from_buffers(
        pa.large_binary(),
        len(column),
        [None, pa.py_buffer(positions), pa.py_buffer(encoded)],
    )
