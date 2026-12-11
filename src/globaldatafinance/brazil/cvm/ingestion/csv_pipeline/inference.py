"""Complete CVM CSV structure checks and exact-text Arrow schemas."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO

import pyarrow as pa

from .....macro_exceptions import DiskFullError, ExtractionError
from .....macro_infra.temporary_files import reserve_temporary_path
from ..content_fingerprint import CONTRACT_VERSION, RecordDigest
from .models import CsvAnalysis, EncodingPlan
from .records import read_record_blocks
from .source import ReopenableCsvSource, binary_source


def analyse_csv(
    source: ReopenableCsvSource,
    utf8_source: Path | None,
    plan: EncodingPlan,
) -> CsvAnalysis:
    """Validate every record and fingerprint all decoded source fields."""
    with binary_source(source, utf8_source, plan) as raw:
        blocks = read_record_blocks(raw, str(source.source_path))
        header_record, first_rows = _header_and_rows(source, blocks)
        header = tuple(header_record.decode('utf-8').split(';'))
        validate_header(header)
        digest = RecordDigest(header)
        expected = len(header) - 1
        padding_cache: dict[int, bytes] = {}
        rows = 0
        max_record_bytes = len(header_record) + 2
        short_rows_seen = False
        for block in _with_first_block(first_rows, blocks):
            if all(record.count(b';') == expected for record in block):
                digest.update_records(block)
                max_record_bytes = max(
                    max_record_bytes, 2 + max(map(len, block))
                )
            else:
                short_rows_seen = True
                max_record_bytes = _digest_short_block(
                    source,
                    header,
                    rows,
                    block,
                    digest,
                    padding_cache,
                    max_record_bytes,
                )
            rows += len(block)
    return CsvAnalysis(
        header=header,
        rows=rows,
        content_sha256=digest.hexdigest(),
        max_record_bytes=max_record_bytes,
        short_rows_seen=short_rows_seen,
    )


@contextmanager
def normalize_short_rows(
    source: ReopenableCsvSource,
    utf8_source: Path | None,
    plan: EncodingPlan,
    staging_dir: Path,
    header: tuple[str, ...],
) -> Iterator[Path]:
    """Own one unique UTF-8 normalization spool through its conversion."""
    normalized: Path | None = None
    try:
        try:
            normalized = reserve_temporary_path(
                staging_dir / 'cvm-normalized', suffix='.csv'
            )
            with (
                binary_source(source, utf8_source, plan) as raw,
                normalized.open('wb') as target,
            ):
                blocks = read_record_blocks(raw, str(source.source_path))
                header_record, first_rows = _header_and_rows(source, blocks)
                if tuple(header_record.decode('utf-8').split(';')) != header:
                    raise ExtractionError(
                        str(source.source_path),
                        'CSV header changed while normalizing short rows',
                    )
                target.write(header_record + b'\n')
                padding_cache: dict[int, bytes] = {}
                rows = 0
                for block in _with_first_block(first_rows, blocks):
                    _write_padded_block(
                        source, header, rows, block, target, padding_cache
                    )
                    rows += len(block)
        except OSError as error:
            if getattr(error, 'errno', None) == 28:
                raise DiskFullError(str(staging_dir)) from error
            raise ExtractionError(
                str(source.source_path),
                f'Could not normalize short CSV rows: {error}',
            ) from error
        yield normalized
    finally:
        if normalized is not None:
            normalized.unlink(missing_ok=True)


def build_schema(analysis: CsvAnalysis) -> pa.Schema:
    """Keep every field as text, including empty and header-only columns."""
    return pa.schema(
        [pa.field(name, pa.string()) for name in analysis.header],
        metadata={
            b'cvm.contract': CONTRACT_VERSION,
            b'cvm.content-sha256': analysis.content_sha256.encode('ascii'),
        },
    )


def validate_header(header: tuple[str, ...]) -> None:
    """Reject absent, unusable, and duplicate headers.

    The record reader already rejects any record, including the header, with
    more than ``MAX_COLUMNS`` fields.
    """
    if not header or not all(column.strip() for column in header):
        raise ExtractionError('CVM CSV', 'CSV member has no usable header')
    if len(set(header)) != len(header):
        raise ExtractionError(
            'CVM CSV', 'CSV member has duplicate header column names'
        )


def _extra_fields_error(
    source: ReopenableCsvSource,
    header: tuple[str, ...],
    record: int,
    content: bytes,
) -> ExtractionError:
    """Describe the first record with more fields than its header."""
    text = content.decode('utf-8')
    return ExtractionError(
        str(source.source_path),
        f'CSV structure error source={source.source_path.name}; '
        f'member={source.member_name}; record={record}; '
        f'line={record + 1}; '
        f'expected_fields={len(header)}; '
        f'observed_fields={len(text.split(";"))}; '
        f'value={text[:80]!r}',
    )


def _padding_suffix(missing: int, cache: dict[int, bytes]) -> bytes:
    """Return cached trailing semicolon padding plus newline."""
    if not missing:
        return b'\n'
    suffix = cache.get(missing)
    if suffix is None:
        suffix = b';' * missing + b'\n'
        cache[missing] = suffix
    return suffix


def _digest_short_block(
    source: ReopenableCsvSource,
    header: tuple[str, ...],
    previous_rows: int,
    block: list[bytes],
    digest: RecordDigest,
    padding_cache: dict[int, bytes],
    max_record_bytes: int,
) -> int:
    """Digest records with streaming padding without materializing copies."""
    expected = len(header) - 1
    for index, record in enumerate(block):
        missing = expected - record.count(b';')
        if missing < 0:
            raise _extra_fields_error(
                source, header, previous_rows + index + 1, record
            )
        digest.update_record_parts(
            record, _padding_suffix(missing, padding_cache)
        )
        record_bytes = len(record) + missing + 2
        if record_bytes > max_record_bytes:
            max_record_bytes = record_bytes
    return max_record_bytes


def _write_padded_block(
    source: ReopenableCsvSource,
    header: tuple[str, ...],
    previous_rows: int,
    block: list[bytes],
    target: BinaryIO,
    padding_cache: dict[int, bytes],
) -> None:
    """Stream padded UTF-8 records into the normalized spool file."""
    expected = len(header) - 1
    for index, record in enumerate(block):
        missing = expected - record.count(b';')
        if missing < 0:
            raise _extra_fields_error(
                source, header, previous_rows + index + 1, record
            )
        target.write(record)
        target.write(_padding_suffix(missing, padding_cache))


def _header_and_rows(
    source: ReopenableCsvSource, blocks: Iterator[list[bytes]]
) -> tuple[bytes, list[bytes]]:
    """Split the header from the first record block of a CSV member."""
    first_block = next(blocks, None)
    if first_block is None:
        raise ExtractionError(
            str(source.source_path), 'CSV member has no header'
        )
    return first_block[0], first_block[1:]


def _with_first_block(
    first_rows: list[bytes], blocks: Iterator[list[bytes]]
) -> Iterator[list[bytes]]:
    """Resume the record stream after the header without empty blocks."""
    if first_rows:
        yield first_rows
    yield from blocks
