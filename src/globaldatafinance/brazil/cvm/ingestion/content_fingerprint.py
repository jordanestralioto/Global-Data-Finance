"""Canonical CVM record fingerprints shared by input and output validation."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from functools import lru_cache
from typing import TYPE_CHECKING

from ....macro_infra.arrow_values import arrow_scalar

if TYPE_CHECKING:
    from pyarrow import RecordBatch, Scalar

CONTRACT_VERSION = b'exact-text-v1'


class RecordDigest:
    """Hash unambiguous normalized records independently of batch sizes."""

    def __init__(self, header: Sequence[str]) -> None:
        """Bind the digest to the contract and ordered header."""
        self._digest = hashlib.sha256(CONTRACT_VERSION + b'\x00')
        self.update(header)

    def update(self, row: Sequence[str]) -> None:
        """Add one decoded record, preserving every field character."""
        self._digest.update((';'.join(row) + '\n').encode('utf-8'))

    def update_records(self, records: Sequence[bytes]) -> None:
        """Add UTF-8 records whose fields are already joined by semicolons."""
        if len(records) == 1:
            self._digest.update(records[0])
            self._digest.update(b'\n')
        elif records:
            self._digest.update(b'\n'.join(records))
            self._digest.update(b'\n')

    def update_record_parts(self, record: bytes, suffix: bytes) -> None:
        """Add one UTF-8 record followed by its padding and newline suffix."""
        self._digest.update(record)
        self._digest.update(suffix)

    def update_batch(self, batch: RecordBatch) -> None:
        """Hash a bounded text batch without creating Python field objects."""
        import pyarrow as pa
        import pyarrow.compute as pc

        if any(column.null_count for column in batch.columns):
            raise ValueError('Exact-text CVM Parquet contains nulls')
        separator, terminator, empty = _text_separators()
        joined = pc.binary_join_element_wise(*batch.columns, separator)
        rows = pc.binary_join_element_wise(joined, terminator, empty)
        _, offsets, payload = rows.buffers()
        positions = pa.Array.from_buffers(
            pa.int32(), len(rows) + 1, [None, offsets], offset=rows.offset
        )
        start, end = positions[0].as_py(), positions[-1].as_py()
        self._digest.update(memoryview(payload)[start:end])

    def hexdigest(self) -> str:
        """Return the fingerprint of the header and all observed records."""
        return self._digest.hexdigest()


@lru_cache(maxsize=1)
def _text_separators() -> tuple[Scalar, Scalar, Scalar]:
    """Return the field, record, and join separators as string scalars."""
    import pyarrow as pa

    return (
        arrow_scalar(';', pa.string()),
        arrow_scalar('\n', pa.string()),
        arrow_scalar('', pa.string()),
    )
