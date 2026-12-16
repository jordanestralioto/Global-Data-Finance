"""Contextual integrity diagnostics for B3 COTAHIST records."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from ....macro_exceptions import ExtractionError
from .async_execution import check_phase_cancellation
from .layout import B3_QUOTATION_WIDTH

COTAHIST_RECORD_WIDTH = B3_QUOTATION_WIDTH
_COTAHIST_MAX_LATIN1_CONTENT_BYTES = COTAHIST_RECORD_WIDTH + 2
_COTAHIST_MAX_LINE_ENDING_BYTES = 2
# Each Latin-1 character takes at most two bytes on the UTF-8 wire.
_COTAHIST_MAX_PHYSICAL_LINE_BYTES = (
    2 * COTAHIST_RECORD_WIDTH + _COTAHIST_MAX_LINE_ENDING_BYTES
)


class CotahistLineTooLongError(ValueError):
    """Indicate that a physical COTAHIST line exceeds its byte limit."""


class BoundedLineSource(Protocol):
    """Provide bounded binary lines from files and ZIP members."""

    def readline(self, size: int = -1, /) -> bytes:
        """Read no more than ``size`` bytes from the source."""
        ...


@dataclass(frozen=True)
class B3RawLine:
    """Preserve one bounded physical source line and its terminator."""

    content: bytes
    terminator: bytes
    context: B3RecordContext

    @property
    def complete_bytes(self) -> bytes:
        """Return the exact physical line bytes as read from the source."""
        return self.content + self.terminator

    @property
    def layout_bytes(self) -> bytes:
        """Return the fixed-width representation for parsing and Parquet."""
        return _quotation_layout_bytes(self.content)


def _quotation_layout_bytes(content: bytes) -> bytes:
    """Recognize only an expanded UTF-8 quote that fits Latin-1 exactly."""
    if len(content) <= COTAHIST_RECORD_WIDTH or not content.startswith(b'01'):
        return content
    try:
        layout = content.decode('utf-8').encode('latin-1')
    except (UnicodeDecodeError, UnicodeEncodeError):
        return content
    return layout if len(layout) == COTAHIST_RECORD_WIDTH else content


def split_line_terminator(raw_line: bytes) -> tuple[bytes, bytes]:
    """Remove exactly one physical line ending."""
    if raw_line.endswith(b'\r\n'):
        return raw_line[:-2], b'\r\n'
    if raw_line.endswith((b'\n', b'\r')):
        return raw_line[:-1], raw_line[-1:]
    return raw_line, b''


def iter_bounded_cotahist_lines(
    source: BoundedLineSource,
) -> Iterator[tuple[int, bytes]]:
    """Read physical records with a byte cap before callers decode them."""
    line_number = 0
    while raw_line := source.readline(_COTAHIST_MAX_PHYSICAL_LINE_BYTES + 1):
        if line_number % 128 == 0:
            check_phase_cancellation()
        line_number += 1
        if len(raw_line) > _COTAHIST_MAX_LATIN1_CONTENT_BYTES:
            content, _ = split_line_terminator(raw_line)
            if len(raw_line) > _COTAHIST_MAX_PHYSICAL_LINE_BYTES or (
                len(_quotation_layout_bytes(content))
                > _COTAHIST_MAX_LATIN1_CONTENT_BYTES
            ):
                raise CotahistLineTooLongError(
                    f'physical line {line_number} exceeds the COTAHIST '
                    'physical-line limit of '
                    f'{_COTAHIST_MAX_LATIN1_CONTENT_BYTES} content bytes '
                    'without a lossless UTF-8 quotation'
                )
        yield line_number, raw_line


@dataclass(frozen=True)
class B3RecordContext:
    """Locate one B3 record without exposing an unbounded source line."""

    source_basename: str
    zip_member: str
    physical_line: int
    logical_record: int
    record_type: str = ''
    field_name: str = ''
    raw_preview: str = ''

    def with_field(self, field_name: str, raw_value: str) -> B3RecordContext:
        """Return a field-specific context with a safe bounded preview."""
        preview = raw_value.replace('\r', '\\r').replace('\n', '\\n')[:80]
        return B3RecordContext(
            source_basename=self.source_basename,
            zip_member=self.zip_member,
            physical_line=self.physical_line,
            logical_record=self.logical_record,
            record_type=self.record_type,
            field_name=field_name,
            raw_preview=preview,
        )

    def extraction_error(self, cause: Exception | str) -> ExtractionError:
        """Build the public error with every available integrity coordinate."""
        cause_text = (
            str(cause)
            if isinstance(cause, str)
            else f'{type(cause).__name__}: {cause}'
        )
        return ExtractionError(
            self.source_basename,
            'source='
            f'{self.source_basename}; member={self.zip_member}; '
            f'record={self.logical_record}; line={self.physical_line}; '
            f'field={self.field_name or "record"}; '
            f'value={self.raw_preview!r}; cause={cause_text}',
        )


def sha256_file(
    path: Path, *, cancellation_check: Callable[[], None] | None = None
) -> str:
    """Hash a source artifact using a fixed-size input buffer."""
    digest = hashlib.sha256()
    with path.open('rb') as source:
        while chunk := source.read(1024 * 1024):
            check_phase_cancellation()
            if cancellation_check is not None:
                cancellation_check()
            digest.update(chunk)
    return digest.hexdigest()
