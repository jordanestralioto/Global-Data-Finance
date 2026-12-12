"""Bounded physical records and exact QUOTE_NONE content fingerprints."""

from __future__ import annotations

import codecs
from collections.abc import Iterator
from typing import BinaryIO

from .....macro_exceptions import ExtractionError
from ..content_defects import CvmContentError
from .constants import MAX_COLUMNS, MAX_RECORD_BYTES

READ_BYTES = 16 * 1024
_LF_BYTE = 10
_CR_BYTE = 13


class _PendingRecord:
    """Accumulate one cross-chunk physical record linearly with bounded RAM."""

    def __init__(self) -> None:
        self._parts: list[bytes] = []
        self._decoder: codecs.IncrementalDecoder | None = None
        self.total_bytes = 0
        self.semicolons = 0
        self.ends_cr = False
        self._utf8_error: UnicodeDecodeError | None = None

    def __bool__(self) -> bool:
        return self.total_bytes > 0

    def append(self, part: bytes, *, terminator_bytes: int = 0) -> None:
        """Append bytes of the current record and validate UTF-8 per chunk."""
        if part:
            self._parts.append(part)
            self.total_bytes += len(part)
            self.semicolons += part.count(b';')
            self.ends_cr = part[-1] == _CR_BYTE
            self._validate_utf8_chunk(part)
        self.total_bytes += terminator_bytes

    def check_byte_limit(self, source: str, line_number: int) -> None:
        """Fail early when an unterminated record already exceeds the limit."""
        if self.total_bytes > MAX_RECORD_BYTES:
            self.clear()
            raise CvmContentError(
                source,
                f'CSV record exceeds {MAX_RECORD_BYTES} UTF-8 bytes; '
                f'line={line_number}',
            )

    def finish(self, source: str, line_number: int) -> bytes:
        """Validate limits and UTF-8, return content bytes, and reset."""
        self.check_byte_limit(source, line_number)
        if self.semicolons >= MAX_COLUMNS:
            self.clear()
            raise CvmContentError(
                source,
                f'CSV record exceeds {MAX_COLUMNS} columns; '
                f'line={line_number}',
            )
        utf8_error = self._finalize_utf8()
        if utf8_error is not None:
            self.clear()
            raise ExtractionError(
                source, f'CSV record is not valid UTF-8; line={line_number}'
            ) from utf8_error
        parts = self._parts
        if self.ends_cr:
            parts[-1] = parts[-1][:-1]
        record = parts[0] if len(parts) == 1 else b''.join(parts)
        self.clear()
        return record

    def clear(self) -> None:
        """Release buffered fragments and reset incremental UTF-8 state."""
        self._parts.clear()
        if self._decoder is not None:
            self._decoder.reset()
        self.total_bytes = 0
        self.semicolons = 0
        self.ends_cr = False
        self._utf8_error = None

    def _validate_utf8_chunk(self, part: bytes) -> None:
        if self._utf8_error is not None:
            return
        if self._decoder is None:
            if part.isascii():
                return
            self._decoder = codecs.getincrementaldecoder('utf-8')('strict')
        elif part.isascii() and not self._decoder.getstate()[0]:
            return
        try:
            self._decoder.decode(part)
        except UnicodeDecodeError as error:
            self._utf8_error = error

    def _finalize_utf8(self) -> UnicodeDecodeError | None:
        if self._utf8_error is not None:
            return self._utf8_error
        if self._decoder is not None:
            try:
                self._decoder.decode(b'', final=True)
            except UnicodeDecodeError as error:
                return error
        return None


def read_record_blocks(raw: BinaryIO, source: str) -> Iterator[list[bytes]]:
    """Yield valid UTF-8 records split on CR, LF, and CRLF within limits.

    Records keep their bytes without the terminator. A CR at the end of a read
    waits for the next read so that a split CRLF stays one terminator.
    Cross-chunk records accumulate fragments linearly and validate UTF-8
    incrementally per read chunk so large valid records stay bounded in RAM.
    """
    line_number = 0
    pending = _PendingRecord()
    while chunk := raw.read(READ_BYTES):
        start = 0
        if pending.ends_cr:
            start = _consume_cr_boundary(pending, chunk)
            yield [pending.finish(source, line_number + 1)]
            line_number += 1
            if start == len(chunk):
                continue
        end = _last_terminator_end(chunk, start)
        if end == 0:
            pending.append(chunk[start:])
            pending.check_byte_limit(source, line_number + 1)
            continue
        if pending:
            start = _append_first_record(pending, chunk, start, end)
            yield [pending.finish(source, line_number + 1)]
            line_number += 1
        for block in _iter_region_blocks(
            chunk[start:end], source, line_number
        ):
            yield block
            line_number += len(block)
        if end < len(chunk):
            pending.append(chunk[end:])
            pending.check_byte_limit(source, line_number + 1)
    if pending:
        yield [pending.finish(source, line_number + 1)]


def _consume_cr_boundary(pending: _PendingRecord, chunk: bytes) -> int:
    """Attach a split LF to a trailing CR and return the next chunk offset."""
    if chunk[0] == _LF_BYTE:
        pending.append(b'', terminator_bytes=1)
        return 1
    return 0


def _last_terminator_end(chunk: bytes, start: int) -> int:
    """Return the offset after the last usable terminator from start."""
    lf = chunk.rfind(b'\n', start)
    cr = chunk.rfind(b'\r', start, len(chunk) - 1)
    last = max(lf, cr)
    return 0 if last < 0 else last + 1


def _append_first_record(
    pending: _PendingRecord, chunk: bytes, start: int, end: int
) -> int:
    """Finish the pending record at the first terminator in the chunk slice."""
    lf = chunk.find(b'\n', start, end)
    cr = chunk.find(b'\r', start, lf if lf != -1 else end)
    if cr != -1:
        content_end = cr
        next_start = lf + 1 if cr == lf - 1 else cr + 1
    else:
        content_end = lf
        next_start = lf + 1
    pending.append(
        chunk[start:content_end],
        terminator_bytes=next_start - content_end,
    )
    return next_start


def _iter_region_blocks(
    region: bytes, source: str, line_number: int
) -> Iterator[list[bytes]]:
    """Yield valid records from one bounded chunk region or fail in order."""
    if not region:
        return
    records = region.splitlines()
    failure = _first_failure(region, records)
    if failure is None:
        yield records
        return
    index, message, cause = failure
    if index:
        yield records[:index]
    detail = f'{message}; line={line_number + index + 1}'
    if cause is None:
        raise CvmContentError(source, detail)
    raise ExtractionError(source, detail) from cause


def _first_failure(
    region: bytes, records: list[bytes]
) -> tuple[int, str, Exception | None] | None:
    """Locate the first record over a limit or with invalid UTF-8."""
    first = _first_limit_failure(region, records)
    if region.isascii():
        return None if first is None else (first[0], first[1], None)
    try:
        region.decode('utf-8')
    except UnicodeDecodeError:
        stop = len(records) if first is None else first[0]
        for index in range(stop):
            try:
                records[index].decode('utf-8')
            except UnicodeDecodeError as error:
                return index, 'CSV record is not valid UTF-8', error
    return None if first is None else (first[0], first[1], None)


def _first_limit_failure(
    region: bytes, records: list[bytes]
) -> tuple[int, str] | None:
    """Locate the first record that exceeds the byte or column limit."""
    first: tuple[int, str] | None = None
    if len(region) > MAX_RECORD_BYTES:
        for index, line in enumerate(region.splitlines(keepends=True)):
            if len(line) > MAX_RECORD_BYTES:
                first = (
                    index,
                    f'CSV record exceeds {MAX_RECORD_BYTES} UTF-8 bytes',
                )
                break
    if region.count(b';') >= MAX_COLUMNS:
        limit = len(records) if first is None else first[0]
        for index in range(limit):
            if records[index].count(b';') >= MAX_COLUMNS:
                return index, f'CSV record exceeds {MAX_COLUMNS} columns'
    return first
