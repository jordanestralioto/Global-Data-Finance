"""Process validated COTAHIST rows into private Parquet output."""

from __future__ import annotations

import contextlib
import hashlib
from collections.abc import Callable
from functools import partial
from pathlib import Path

from ......core import get_logger
from ......macro_exceptions import ExtractionError
from ...async_execution import CancellationSignal
from ...cotahist_parser import CotahistParserB3
from ...integrity import sha256_file
from ...models import ValidatedCotahistSource
from ...parquet_writer.schema import build_b3_schema
from ...parquet_writer.session import (
    RECORD_BATCH_LIMIT,
    B3ParquetWriterSession,
    discard_unpublished_artifact,
)
from ..types import SourceExtractionResult
from .replay import LineReader, preflight_source, validate_source_replay
from .source_rows import SourceRows
from .writer import SourceOutput

logger = get_logger(__name__)

CANCELLATION_LINE_STRIDE: int = 1_000


class ProcessingCancelledError(ExtractionError):
    """Internal cooperative cancellation requested by the parent process."""

    def __init__(
        self, source: str, message: str = 'Extraction cancelled by parent'
    ) -> None:
        """Initialize cancellation error with source context.

        Args:
            source: Path or name of the source being processed.
            message: Informative cancellation explanation.
        """
        super().__init__(source, message)


class ZipProcessorB3:
    """Write at most one private Arrow artifact for one source file."""

    def __init__(
        self,
        zip_reader: LineReader,
        parser_factory: Callable[[], CotahistParserB3] = CotahistParserB3,
        *,
        python_record_limit: int = RECORD_BATCH_LIMIT,
        cancel_event: CancellationSignal | None = None,
    ) -> None:
        """Store factories; each worker receives an isolated parser state."""
        if python_record_limit <= 0:
            raise ValueError('python_record_limit must be positive')
        self.zip_reader = zip_reader
        self.parser_factory = parser_factory
        self.python_record_limit = python_record_limit
        self.cancel_event = cancel_event

    def _check_cancellation(self, source: Path) -> None:
        """Raise ProcessingCancelledError once cancellation is signaled."""
        if self.cancel_event is not None and self.cancel_event.is_set():
            raise ProcessingCancelledError(str(source))

    def process(
        self,
        source_path: str | Path,
        target_tpmerc_codes: set[str],
        temp_output: Path,
        *,
        source_descriptor: ValidatedCotahistSource | None = None,
        all_markets: bool = False,
        schema_metadata: dict[bytes, bytes] | None = None,
    ) -> SourceExtractionResult:
        """Parse one source with bounded line runs and selected-row chunks."""
        source = Path(source_path)
        self._check_cancellation(source)
        descriptor = source_descriptor or preflight_source(
            self.zip_reader, source, target_tpmerc_codes, all_markets
        )
        if descriptor.path.resolve() != source.resolve():
            raise ExtractionError(
                str(source),
                'Validated B3 source descriptor has a different path',
            )
        parser = self.parser_factory()
        session: B3ParquetWriterSession | None = None

        try:
            session, member, schema_fingerprint_value, parsed_digest = (
                self._process_strict_rows(
                    parser,
                    source,
                    target_tpmerc_codes,
                    temp_output,
                    descriptor,
                    all_markets,
                    schema_metadata,
                )
            )
            if session is not None:
                session.close()
                written = session.rows_written
            else:
                written = 0

            if (
                parser.metrics.selected_records
                != parser.metrics.parsed_records
                or parser.metrics.parsed_records != written
            ):
                raise ExtractionError(
                    str(source),
                    'B3 parser/write row-count invariant was violated',
                )
            return SourceExtractionResult(
                source_path=source,
                zip_member=member,
                source=descriptor,
                temp_path=temp_output if session is not None else None,
                selected_records=parser.metrics.selected_records,
                parsed_records=parser.metrics.parsed_records,
                written_records=written,
                metrics=parser.metrics,
                schema_fingerprint=schema_fingerprint_value,
                expected_rows_sha256=descriptor.expected_rows_sha256,
                parsed_rows_sha256=parsed_digest,
            )
        except ProcessingCancelledError:
            if session is not None:
                with contextlib.suppress(Exception):
                    session.close()
            discard_unpublished_artifact(temp_output)
            logger.info('B3 source processing cancelled: %s', source)
            raise
        except Exception:
            if session is not None:
                with contextlib.suppress(Exception):
                    session.close()
            discard_unpublished_artifact(temp_output)
            logger.exception('B3 source processing failed: %s', source)
            raise

    def _process_strict_rows(
        self,
        parser: CotahistParserB3,
        source: Path,
        target_tpmerc_codes: set[str],
        temp_output: Path,
        descriptor: ValidatedCotahistSource,
        all_markets: bool,
        schema_metadata: dict[bytes, bytes] | None,
    ) -> tuple[B3ParquetWriterSession | None, str, str, str]:
        """Replay validated lines into bounded columnar or scalar rows."""
        schema = build_b3_schema(metadata=schema_metadata)
        rows = SourceRows(
            parser,
            limit=self.python_record_limit,
            schema=schema,
            target_tpmerc_codes=target_tpmerc_codes,
            all_markets=all_markets,
            source_year=descriptor.year,
            source_sha256=descriptor.content_sha256,
        )
        output = SourceOutput(temp_output, schema)
        member = descriptor.member
        lines_read = 0
        content_digest = hashlib.sha256()

        cancellation_check = partial(self._check_cancellation, source)
        outer_digest = sha256_file(
            source, cancellation_check=cancellation_check
        )
        if outer_digest != descriptor.outer_sha256:
            raise ExtractionError(
                source.name,
                'COTAHIST input changed after catalog preflight',
            )
        try:
            self._check_cancellation(source)
            for raw_line in self.zip_reader.iter_raw_lines(
                str(source), expected_member=descriptor.member
            ):
                lines_read += 1
                if lines_read % CANCELLATION_LINE_STRIDE == 0:
                    self._check_cancellation(source)
                content_digest.update(raw_line.complete_bytes)
                member = raw_line.context.zip_member or member
                chunks = rows.add(raw_line)
                if chunks:
                    self._check_cancellation(source)
                    output.write(chunks)
            self._check_cancellation(source)
            output.write(rows.finish())
            validate_source_replay(
                source,
                descriptor,
                parser,
                content_digest.hexdigest(),
                output.digest.hexdigest(),
                cancellation_check=cancellation_check,
            )
            return (
                output.session,
                member,
                output.fingerprint,
                output.digest.hexdigest(),
            )
        except Exception:
            if output.session is not None:
                with contextlib.suppress(Exception):
                    output.session.close()
            raise
        finally:
            rows.clear()
