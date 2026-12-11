"""Persistent bounded Arrow writer sessions for one B3 Parquet artifact."""

from __future__ import annotations

import csv
import io
import traceback
from collections.abc import Callable, Iterable, Sequence
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .....core import get_logger
from .....macro_exceptions import ExtractionError
from .schema import B3_STRING_COLUMNS

if TYPE_CHECKING:
    from pyarrow import Schema

logger = get_logger(__name__)

ROW_GROUP_LIMIT = 200_000
RECORD_BATCH_LIMIT = 25_000
_NULL_SENTINEL = '__GLOBALDATAFINANCE_NULL__'
_arrow: tuple[Any, Any, Any] | None = None


def _get_arrow() -> tuple[Any, Any, Any]:
    """Return cached (pyarrow, pyarrow.csv, pyarrow.parquet) modules."""
    global _arrow
    if _arrow is None:
        import pyarrow as pa
        import pyarrow.csv as pacsv
        import pyarrow.parquet as pq

        _arrow = (pa, pacsv, pq)
    return _arrow


class B3ParquetWriterSession:
    """Write one B3 artifact without rewriting prior row groups."""

    def __init__(self, row_group_limit: int = ROW_GROUP_LIMIT) -> None:
        """Initialize an unopened bounded session."""
        self.row_group_limit = row_group_limit
        self.path: Path | None = None
        self.schema: Schema | None = None
        self._writer: Any | None = None
        self._pending_batches: list[Any] = []
        self._pending_rows = 0
        self.rows_written = 0
        self._state = 'NEW'

    @property
    def state(self) -> str:
        """Return the lifecycle state of this writer session."""
        return self._state

    def open(self, path: Path, schema: Schema) -> B3ParquetWriterSession:
        """Open a writer with the fixed B3 physical Parquet configuration."""
        if self._state != 'NEW':
            raise RuntimeError(
                'B3 Parquet writer session can only be opened from NEW'
            )
        if self.row_group_limit <= 0:
            raise ValueError('row_group_limit must be positive')
        _, _, pq = _get_arrow()
        path_existed = path.exists()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            writer = pq.ParquetWriter(
                path,
                schema,
                compression='zstd',
                compression_level=3,
                write_statistics=True,
                version='1.0',
                use_dictionary=list(B3_STRING_COLUMNS),
            )
        except Exception as error:
            self.path = None
            self.schema = None
            self._writer = None
            self._state = 'NEW'
            # The failed constructor's frame still owns the opened output
            # stream; Windows cannot unlink a file while that handle lives.
            traceback.clear_frames(error.__traceback__)
            if not path_existed:
                discard_unpublished_artifact(path)
            raise
        self.path = path
        self.schema = schema
        self._writer = writer
        self._state = 'OPEN'
        return self

    @staticmethod
    def _csv_rows_to_batches(
        rows: Iterable[Iterable[str | bytes | None]],
        schema: Schema,
    ) -> list[Any]:
        """Feed canonical string rows to Arrow CSV with explicit types."""
        pa, pacsv, _ = _get_arrow()

        binary_indices = [
            index
            for index, field in enumerate(schema)
            if pa.types.is_fixed_size_binary(field.type)
        ]
        if len(binary_indices) != 1:
            raise ExtractionError(
                'B3 Parquet',
                'Canonical schema must contain one fixed-size binary field',
            )
        binary_index = binary_indices[0]
        binary_field = schema.field(binary_index)
        csv_fields = [
            field
            for index, field in enumerate(schema)
            if index != binary_index
        ]
        csv_schema = pa.schema(csv_fields)
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator='\n')
        column_names = tuple(field.name for field in csv_fields)
        original_records: list[bytes] = []
        for row_number, row in enumerate(rows, start=1):
            row_values = list(row)
            if len(row_values) != len(schema.names):
                raise ExtractionError(
                    'B3 Parquet',
                    'Canonical B3 row has an incompatible width: '
                    f'row={row_number}; expected={len(schema.names)}; '
                    f'observed={len(row_values)}',
                )
            original_record = row_values.pop(binary_index)
            if not isinstance(original_record, bytes):
                raise ExtractionError(
                    'B3 Parquet',
                    'Original quotation must be a byte string: '
                    f'row={row_number}',
                )
            if len(original_record) != binary_field.type.byte_width:
                raise ExtractionError(
                    'B3 Parquet',
                    'Original quotation has an incompatible byte width: '
                    f'row={row_number}; '
                    f'expected={binary_field.type.byte_width}; '
                    f'observed={len(original_record)}',
                )
            original_records.append(original_record)
            _reject_reserved_sentinel(row_values, column_names, row_number)
            writer.writerow(
                _NULL_SENTINEL if value is None else value
                for value in row_values
            )
        table = pacsv.read_csv(
            pa.py_buffer(buffer.getvalue().encode('utf-8')),
            read_options=pacsv.ReadOptions(
                column_names=list(csv_schema.names),
                use_threads=False,
            ),
            parse_options=pacsv.ParseOptions(delimiter=','),
            convert_options=pacsv.ConvertOptions(
                column_types=csv_schema,
                null_values=[_NULL_SENTINEL],
                strings_can_be_null=True,
                quoted_strings_can_be_null=False,
            ),
        )
        record_count = table.num_rows
        if record_count != len(original_records):
            raise ExtractionError(
                'B3 Parquet',
                'Canonical B3 row count differs after CSV conversion: '
                f'expected={len(original_records)}; observed={record_count}',
            )
        binary_values = b''.join(original_records)
        binary_array = pa.Array.from_buffers(
            binary_field.type,
            record_count,
            [None, pa.py_buffer(binary_values)],
        )
        arrays = []
        csv_index = 0
        for index in range(len(schema)):
            if index == binary_index:
                arrays.append(binary_array)
            else:
                arrays.append(table.column(csv_index).combine_chunks())
                csv_index += 1
        canonical_table = pa.Table.from_arrays(arrays, schema=schema)
        return list(
            canonical_table.to_batches(max_chunksize=RECORD_BATCH_LIMIT)
        )

    def write_batches(
        self,
        batches: Iterable[Any],
        *,
        batch_observer: Callable[[Any], None] | None = None,
    ) -> None:
        """Copy typed Arrow batches, observing each before it is buffered."""
        if self._writer is None or self.schema is None:
            raise RuntimeError('B3 Parquet writer session is not open')
        for batch in batches:
            if batch.schema != self.schema:
                raise ExtractionError(
                    str(self.path), 'B3 source Parquet schema is incompatible'
                )
            if batch_observer is not None:
                batch_observer(batch)
            self._pending_batches.append(batch)
            self._pending_rows += batch.num_rows
            if self._pending_rows >= self.row_group_limit:
                self.flush_row_group()

    def flush_row_group(self) -> None:
        """Persist at most one bounded Arrow row group."""
        if not self._pending_batches:
            return
        if self._writer is None or self.schema is None:
            raise RuntimeError('B3 Parquet writer session is not open')
        pa, _, _ = _get_arrow()
        table = pa.Table.from_batches(
            self._pending_batches, schema=self.schema
        )
        offset = 0
        while offset < table.num_rows:
            size = min(self.row_group_limit, table.num_rows - offset)
            self._writer.write_table(
                table.slice(offset, size), row_group_size=self.row_group_limit
            )
            self.rows_written += size
            offset += size
        self._pending_batches.clear()
        self._pending_rows = 0

    def close(self) -> None:
        """Flush, close, and validate the one artifact exactly once."""
        if self._state == 'NEW':
            raise RuntimeError('B3 Parquet writer session has not been opened')
        if self._state == 'CLOSED':
            self._pending_batches.clear()
            self._pending_rows = 0
            self._writer = None
            return
        try:
            self.flush_row_group()
            if self._writer is not None:
                self._writer.close()
                self._writer = None
            self._pending_batches.clear()
            self._pending_rows = 0
            self.validate()
        finally:
            if self._writer is not None:
                writer = self._writer
                self._writer = None
                with suppress(Exception):
                    writer.close()
            self._pending_batches.clear()
            self._pending_rows = 0
            self._state = 'CLOSED'

    def validate(self) -> None:
        """Reopen the artifact and prove schema and row-count integrity."""
        if self.path is None or self.schema is None:
            raise RuntimeError('B3 Parquet writer session has no artifact')
        _, _, pq = _get_arrow()
        with pq.ParquetFile(self.path) as parquet:
            metadata = parquet.metadata
            if metadata is None or metadata.num_rows != self.rows_written:
                raise ExtractionError(
                    str(self.path), 'B3 Parquet row count validation failed'
                )
            if parquet.schema_arrow != self.schema:
                raise ExtractionError(
                    str(self.path), 'B3 Parquet schema validation failed'
                )
            if b'pandas' in (parquet.schema_arrow.metadata or {}):
                raise ExtractionError(
                    str(self.path),
                    'B3 Parquet unexpectedly contains pandas metadata',
                )


def discard_unpublished_artifact(path: Path) -> None:
    """Remove a failed private artifact without replacing the caller's error.

    A removal failure is logged with its cause instead of raised, so the
    error that made the artifact unpublishable stays the reported one.
    """
    try:
        path.unlink(missing_ok=True)
    except OSError:
        logger.warning(
            'B3 Parquet temporary cleanup failed: %s', path, exc_info=True
        )


def _reject_reserved_sentinel(
    values: Sequence[str | bytes | None],
    column_names: Iterable[str],
    row_number: int,
) -> None:
    """Reject the private null marker when it arrives as real CSV data."""
    names = tuple(column_names)
    for index, value in enumerate(values):
        if value == _NULL_SENTINEL:
            column = names[index] if index < len(names) else str(index)
            raise ExtractionError(
                'B3 Parquet',
                'Reserved null sentinel is not valid input data: '
                f'row={row_number}; column={column!r}',
            )
