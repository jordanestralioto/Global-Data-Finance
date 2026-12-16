"""Order one source's selected quotations into bounded Arrow write chunks."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ...cotahist_parser import CotahistParserB3, CsvRow
from ...cotahist_parser.columnar import (
    QUOTE_RUN_LIMIT,
    QuoteRun,
    typed_quote_batch,
)
from ...parquet_writer.session import (
    RECORD_BATCH_LIMIT,
    B3ParquetWriterSession,
)

if TYPE_CHECKING:
    from pyarrow import RecordBatch, Schema

    from ...integrity import B3RawLine

_MIN_INTERRUPTED_RUN = 64


class SourceRows:
    """Convert quotations in source order and release exact write chunks.

    Columnar runs and scalar rows share one pending Arrow buffer. Runs hold
    at most ``QUOTE_RUN_LIMIT`` lines, bounding conversion memory apart from
    the chunk size. Every chunk holds exactly ``limit`` selected rows except
    the last, which preserves the batch and row-group boundaries of the
    scalar writer. A parser subclass always uses its own scalar contract.
    """

    def __init__(
        self,
        parser: CotahistParserB3,
        *,
        limit: int,
        schema: Schema,
        target_tpmerc_codes: set[str],
        all_markets: bool,
        source_year: int | None,
        source_sha256: str,
    ) -> None:
        """Bind one source's parser, selection, and record bound."""
        if limit <= 0:
            raise ValueError('limit must be positive')
        self._parser = parser
        self._limit = limit
        self._schema = schema
        self._options: dict[str, Any] = {
            'target_tpmerc_codes': target_tpmerc_codes,
            'all_markets': all_markets,
            'source_year': source_year,
            'source_sha256': source_sha256,
        }
        self._run = (
            QuoteRun(min(limit, QUOTE_RUN_LIMIT))
            if type(parser) is CotahistParserB3
            else None
        )
        self._rows: list[CsvRow] = []
        self._pending: list[RecordBatch] = []
        self._pending_rows = 0

    def add(self, raw_line: B3RawLine) -> list[RecordBatch]:
        """Consume one physical line and return any complete chunk."""
        run = self._run
        if run is not None and run.add(raw_line):
            if run.full:
                self._convert_run()
            return self._ready()
        self._flush_interrupted_run(
            trailing=raw_line.content.startswith(b'99')
        )
        self._parse_scalar(raw_line)
        return self._ready()

    def finish(self) -> list[RecordBatch]:
        """Convert buffered lines and return the remaining chunks."""
        self._flush_interrupted_run(trailing=True)
        self._convert_rows()
        chunks = self._ready()
        chunks.extend(self._take(self._pending_rows))
        return chunks

    def clear(self) -> None:
        """Release every buffered line, row, and Arrow batch."""
        if self._run is not None:
            self._run.clear()
        self._rows.clear()
        self._pending.clear()
        self._pending_rows = 0

    def _flush_interrupted_run(self, *, trailing: bool) -> None:
        """Keep tiny interrupted runs scalar so fallback rows stay batched."""
        run = self._run
        if run is None or not run.lines:
            return
        small_run = (
            run.limit >= _MIN_INTERRUPTED_RUN
            and len(run.lines) < _MIN_INTERRUPTED_RUN
        )
        if small_run and (not trailing or self._rows):
            self._drain_run_scalar(run)
            return
        self._convert_run()

    def _drain_run_scalar(self, run: QuoteRun) -> None:
        """Replay buffered run lines through scalar parsing and clear run."""
        try:
            for raw_line in run.lines:
                self._parse_scalar(raw_line)
        finally:
            run.clear()

    def _convert_run(self) -> None:
        """Convert the current run, replaying it through scalar rules."""
        run = self._run
        if run is None or not run.lines:
            return
        try:
            batch = typed_quote_batch(
                self._parser, run, schema=self._schema, **self._options
            )
            if batch is None:
                self._drain_run_scalar(run)
            else:
                self._convert_rows()
                self._append(batch)
        finally:
            run.clear()

    def _parse_scalar(self, raw_line: B3RawLine) -> None:
        """Apply the scalar parser contract to one physical line."""
        row = self._parser._parse_bytes_to_csv_row(
            raw_line.layout_bytes, context=raw_line.context, **self._options
        )
        if row is None:
            return
        self._rows.append(row)
        if len(self._rows) >= self._limit:
            self._convert_rows()

    def _convert_rows(self) -> None:
        """Move scalar rows through the strict CSV bridge in order."""
        if not self._rows:
            return
        rows = self._rows
        try:
            batches = [
                batch
                for offset in range(0, len(rows), RECORD_BATCH_LIMIT)
                for batch in B3ParquetWriterSession._csv_rows_to_batches(
                    rows[offset : offset + RECORD_BATCH_LIMIT], self._schema
                )
            ]
        finally:
            rows.clear()
        for batch in batches:
            self._append(batch)

    def _append(self, batch: RecordBatch) -> None:
        """Queue one converted batch behind earlier selected rows."""
        if batch.num_rows:
            self._pending.append(batch)
            self._pending_rows += batch.num_rows

    def _ready(self) -> list[RecordBatch]:
        """Return every complete chunk of exactly ``limit`` rows."""
        chunks: list[RecordBatch] = []
        while self._pending_rows >= self._limit:
            chunks.extend(self._take(self._limit))
        return chunks

    def _take(self, size: int) -> list[RecordBatch]:
        """Remove ``size`` leading rows as compact record-batch slices."""
        import pyarrow as pa

        if not size:
            return []
        parts: list[RecordBatch] = []
        taken = 0
        while taken < size:
            batch = self._pending[0]
            needed = size - taken
            if batch.num_rows <= needed:
                parts.append(self._pending.pop(0))
                taken += batch.num_rows
            else:
                parts.append(batch.slice(0, needed))
                self._pending[0] = batch.slice(needed)
                taken = size
        self._pending_rows -= size
        chunk = pa.concat_batches(parts)
        return [
            chunk.slice(offset, RECORD_BATCH_LIMIT)
            for offset in range(0, size, RECORD_BATCH_LIMIT)
        ]
