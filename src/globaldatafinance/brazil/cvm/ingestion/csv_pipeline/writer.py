"""Streaming Arrow Parquet writing and validation for CVM CSV members."""

from __future__ import annotations

import errno
import hashlib
from collections.abc import Iterable, Iterator
from contextlib import suppress
from pathlib import Path
from typing import NoReturn

import pyarrow as pa
import pyarrow.csv as pacsv
import pyarrow.parquet as pq

from .....macro_exceptions import (
    DiskFullError,
    ExtractionError,
    ParquetWriteError,
)
from .....macro_infra.transactional_publication import FileOperations
from .....macro_infra.transactional_publication.durability import sync_file
from ..parquet_metadata import CONTENT_SHA256_KEY
from ..parquet_validation import validate_parquet_data
from .constants import ROW_GROUP_BYTES, ROW_GROUP_SIZE
from .models import CsvAnalysis, CsvPipelineResult, EncodingPlan
from .source import ReopenableCsvSource, binary_source


def write_parquet(
    source: ReopenableCsvSource,
    utf8_source: Path | None,
    plan: EncodingPlan,
    staged_path: Path,
    analysis: CsvAnalysis,
    schema: pa.Schema,
) -> CsvPipelineResult:
    """Write, close, and reopen one staged Parquet with fixed row groups."""
    try:
        staged_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        _raise_staged_write_error(staged_path, error)
    rows_written = 0
    row_groups: list[int] = []
    writer = None
    try:
        writer = pq.ParquetWriter(
            staged_path,
            schema,
            compression='zstd',
            compression_level=3,
            write_page_checksum=True,
        )
        if analysis.rows:
            rows_written, row_groups = _write_arrow_batches(
                source,
                utf8_source,
                plan,
                writer,
                schema,
                staged_path,
                max_record_bytes=analysis.max_record_bytes,
            )
        writer.close()
        writer = None
    except pa.ArrowException as error:
        raise ExtractionError(
            str(source.source_path),
            f'Could not convert CSV member through Arrow: {error}',
        ) from error
    except (ExtractionError, DiskFullError, ParquetWriteError):
        raise
    except OSError as error:
        _raise_staged_write_error(staged_path, error)
    finally:
        if writer is not None:
            with suppress(OSError):
                writer.close()
    if rows_written != analysis.rows:
        raise ExtractionError(
            str(source.source_path),
            f'CSV row count mismatch: expected {analysis.rows}, '
            f'wrote {rows_written}',
        )
    validate_parquet(source, staged_path, schema, rows_written, row_groups)
    try:
        sync_file(FileOperations(), staged_path)
    except OSError as error:
        _raise_staged_write_error(staged_path, error)
    fingerprint = hashlib.sha256(
        schema.to_string().encode('utf-8')
    ).hexdigest()
    return CsvPipelineResult(
        rows=rows_written,
        schema_fingerprint=fingerprint,
        schema=schema,
        header=analysis.header,
        row_groups=tuple(row_groups),
    )


def _write_arrow_batches(
    source: ReopenableCsvSource,
    utf8_source: Path | None,
    plan: EncodingPlan,
    writer: pq.ParquetWriter,
    schema: pa.Schema,
    output_path: Path,
    *,
    max_record_bytes: int,
) -> tuple[int, list[int]]:
    """Stream explicitly typed Arrow CSV batches into fixed row groups."""
    rows_written = 0
    row_groups: list[int] = []
    row_group_size = min(
        ROW_GROUP_SIZE,
        max(1, ROW_GROUP_BYTES // (max_record_bytes + 8 * len(schema))),
    )
    try:
        with binary_source(source, utf8_source, plan) as opened:
            reader = pacsv.open_csv(
                opened,
                read_options=pacsv.ReadOptions(
                    block_size=max(256 * 1024, 2 * max_record_bytes),
                    use_threads=False,
                ),
                parse_options=pacsv.ParseOptions(
                    delimiter=';',
                    quote_char=False,
                    newlines_in_values=False,
                    ignore_empty_lines=False,
                ),
                convert_options=pacsv.ConvertOptions(
                    column_types=schema,
                    null_values=[],
                    strings_can_be_null=False,
                ),
            )
            for group in _row_group_slices(reader, row_group_size):
                group_rows = sum(batch.num_rows for batch in group)
                _write_row_group(writer, group, schema, output_path)
                rows_written += group_rows
                row_groups.append(group_rows)
    except (ExtractionError, ParquetWriteError, DiskFullError):
        raise
    except OSError as error:
        raise ExtractionError(
            str(source.source_path),
            f'Could not read CSV member through Arrow: {error}',
        ) from error
    return rows_written, row_groups


def _row_group_slices(
    batches: Iterable[pa.RecordBatch], size: int
) -> Iterator[list[pa.RecordBatch]]:
    """Regroup Arrow batches into consecutive slices of ``size`` rows."""
    pending: list[pa.RecordBatch] = []
    pending_rows = 0
    for batch in batches:
        offset = 0
        while offset < batch.num_rows:
            taken = min(size - pending_rows, batch.num_rows - offset)
            pending.append(batch.slice(offset, taken))
            pending_rows += taken
            offset += taken
            if pending_rows == size:
                yield pending
                pending = []
                pending_rows = 0
    if pending_rows:
        yield pending


def _write_row_group(
    writer: pq.ParquetWriter,
    batches: list[pa.RecordBatch],
    schema: pa.Schema,
    output_path: Path,
) -> None:
    """Write one bounded group without constructing Python arrays."""
    table = pa.Table.from_batches(batches, schema=schema)
    try:
        writer.write_table(table, row_group_size=ROW_GROUP_SIZE)
    except OSError as error:
        _raise_staged_write_error(output_path, error)


def validate_parquet(
    source: ReopenableCsvSource,
    path: Path,
    schema: pa.Schema,
    rows: int,
    row_groups: list[int],
) -> None:
    """Read and verify every staged page before publication."""
    try:
        with pq.ParquetFile(path, page_checksum_verification=True) as parquet:
            _validate_parquet_metadata(
                source, parquet, schema, rows, row_groups
            )
            validate_parquet_data(
                parquet,
                rows,
                expected_content_sha256=(schema.metadata or {})[
                    CONTENT_SHA256_KEY
                ].decode('ascii'),
            )
    except (pa.ArrowException, ValueError) as error:
        raise ExtractionError(
            str(source.source_path),
            f'Could not validate staged Parquet data: {error}',
        ) from error
    except OSError as error:
        _raise_staged_write_error(path, error)


def _validate_parquet_metadata(
    source: ReopenableCsvSource,
    parquet: pq.ParquetFile,
    schema: pa.Schema,
    rows: int,
    row_groups: list[int],
) -> None:
    """Check the persisted schema and row-group layout against the source."""
    metadata = parquet.metadata
    if metadata is None or metadata.num_rows != rows:
        raise ExtractionError(
            str(source.source_path),
            'Staged Parquet row count validation failed',
        )
    if not parquet.schema_arrow.equals(schema, check_metadata=True):
        raise ExtractionError(
            str(source.source_path),
            'Staged Parquet schema validation failed',
        )
    metadata_map = parquet.schema_arrow.metadata
    if metadata_map and b'pandas' in metadata_map:
        raise ExtractionError(
            str(source.source_path),
            'Staged Parquet unexpectedly contains pandas metadata',
        )
    observed = [
        metadata.row_group(index).num_rows
        for index in range(metadata.num_row_groups)
    ]
    if observed != row_groups or sum(observed) != rows:
        raise ExtractionError(
            str(source.source_path),
            'Staged Parquet row group validation failed',
        )


def _raise_staged_write_error(path: Path, error: OSError) -> NoReturn:
    """Translate filesystem failures for one staged Parquet artifact."""
    if error.errno == errno.ENOSPC:
        raise DiskFullError(str(path)) from error
    raise ParquetWriteError(str(path), str(error)) from error
