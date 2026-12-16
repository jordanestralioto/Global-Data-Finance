"""Write one B3 source's Arrow chunks to its lazy private artifact."""

from __future__ import annotations

from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING

from ...parquet_writer.schema import schema_fingerprint
from ...parquet_writer.session import B3ParquetWriterSession
from ...parquet_writer.verification import canonical_columns
from ...row_digest import B3OrderedRowDigest

if TYPE_CHECKING:
    from pyarrow import RecordBatch, Schema


class SourceOutput:
    """Open the source artifact on the first selected row and digest rows."""

    def __init__(self, path: Path, schema: Schema) -> None:
        """Bind the private output path and the fixed source schema."""
        self.path = path
        self.schema = schema
        self.session: B3ParquetWriterSession | None = None
        self.fingerprint = ''
        self.digest = B3OrderedRowDigest()

    def write(self, batches: list[RecordBatch]) -> None:
        """Digest each written Arrow batch before the session buffers it."""
        if not batches:
            return
        if self.session is None:
            self.session = B3ParquetWriterSession().open(
                self.path, self.schema
            )
            self.fingerprint = schema_fingerprint(self.schema)
        try:
            self.session.write_batches(batches, batch_observer=self._observe)
        except BaseException:
            with suppress(Exception):
                self.session.close()
            raise

    def _observe(self, batch: RecordBatch) -> None:
        """Hash persisted Arrow values independently of parser rows."""
        self.digest.update_columns(canonical_columns(batch))
