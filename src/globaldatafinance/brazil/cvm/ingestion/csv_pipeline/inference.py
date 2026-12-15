"""Complete CVM CSV structure checks and exact-text Arrow schemas."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pyarrow as pa

from ..content_defects import CvmContentError
from ..content_fingerprint import CONTRACT_VERSION, RecordDigest
from ..parquet_metadata import CONTENT_SHA256_KEY, CONTRACT_KEY
from .models import CsvAnalysis, EncodingPlan
from .records import read_record_blocks
from .source import ReopenableCsvSource, binary_source


def analyse_csv(
    source: ReopenableCsvSource,
    utf8_source: Path | None,
    plan: EncodingPlan,
) -> CsvAnalysis:
    """Validate every record and fingerprint all decoded source fields.

    Every record must have exactly the header's field count. A record with
    fewer fields, including a blank line, or with more fields is rejected
    as a content defect; no record is padded or truncated.
    """
    with binary_source(source, utf8_source, plan) as raw:
        blocks = read_record_blocks(raw, str(source.source_path))
        header_record, first_rows = _header_and_rows(source, blocks)
        header = tuple(header_record.decode('utf-8').split(';'))
        validate_header(header)
        digest = RecordDigest(header)
        expected = len(header) - 1
        rows = 0
        max_record_bytes = len(header_record) + 2
        for block in _with_first_block(first_rows, blocks):
            if not all(record.count(b';') == expected for record in block):
                _reject_field_count(source, header, rows, block)
            digest.update_records(block)
            max_record_bytes = max(max_record_bytes, 2 + max(map(len, block)))
            rows += len(block)
    return CsvAnalysis(
        header=header,
        rows=rows,
        content_sha256=digest.hexdigest(),
        max_record_bytes=max_record_bytes,
    )


def build_schema(analysis: CsvAnalysis) -> pa.Schema:
    """Keep every field as text, including empty and header-only columns."""
    return pa.schema(
        [pa.field(name, pa.string()) for name in analysis.header],
        metadata={
            CONTRACT_KEY: CONTRACT_VERSION,
            CONTENT_SHA256_KEY: analysis.content_sha256.encode('ascii'),
        },
    )


def validate_header(header: tuple[str, ...]) -> None:
    """Reject absent, unusable, and duplicate headers.

    The record reader already rejects any record, including the header, with
    more than ``MAX_COLUMNS`` fields.
    """
    if not header or not all(column.strip() for column in header):
        raise CvmContentError('CVM CSV', 'CSV member has no usable header')
    if len(set(header)) != len(header):
        raise CvmContentError(
            'CVM CSV', 'CSV member has duplicate header column names'
        )


def _reject_field_count(
    source: ReopenableCsvSource,
    header: tuple[str, ...],
    previous_rows: int,
    block: list[bytes],
) -> None:
    """Raise for the first record whose field count differs from the header."""
    expected = len(header) - 1
    for index, record in enumerate(block):
        if record.count(b';') != expected:
            raise _field_count_error(
                source, header, previous_rows + index + 1, record
            )


def _field_count_error(
    source: ReopenableCsvSource,
    header: tuple[str, ...],
    record: int,
    content: bytes,
) -> CvmContentError:
    """Describe one record with missing or extra fields deterministically."""
    text = content.decode('utf-8')
    reason = 'CSV blank line' if not content else 'CSV structure error'
    return CvmContentError(
        str(source.source_path),
        f'{reason} source={source.source_path.name}; '
        f'member={source.member_name}; record={record}; '
        f'line={record + 1}; '
        f'expected_fields={len(header)}; '
        f'observed_fields={len(text.split(";"))}; '
        f'value={text[:80]!r}',
        member=source.member_name,
    )


def _header_and_rows(
    source: ReopenableCsvSource, blocks: Iterator[list[bytes]]
) -> tuple[bytes, list[bytes]]:
    """Split the header from the first record block of a CSV member."""
    first_block = next(blocks, None)
    if first_block is None:
        raise CvmContentError(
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
