"""CVM-owned orchestration of exact CSV-to-Parquet preservation."""

from __future__ import annotations

import zipfile
from pathlib import Path

from .....core.archive_safety import ArchiveSafetyLimits
from ..content_defects import CvmContentError
from ..parquet_metadata import (
    SOURCE_ARCHIVE_KEY,
    SOURCE_ARCHIVE_SHA256_KEY,
    SOURCE_ENCODING_KEY,
    SOURCE_MEMBER_KEY,
)
from ..source_inventory import archive_fingerprint
from .models import CsvAnalysis, CsvPipelineResult, EncodingPlan
from .source import ReopenableCsvSource, detect_encoding, prepare_utf8_source


class CvmCsvParquetPipeline:
    """Preserve one complete CVM CSV member through explicit text schemas."""

    def __init__(
        self,
        source_path: str | Path,
        csv_member: str,
        *,
        limits: ArchiveSafetyLimits | None = None,
        source_sha256: str | None = None,
        archive: zipfile.ZipFile | None = None,
    ) -> None:
        """Store the reopenable source used by all pipeline passes."""
        self.source = ReopenableCsvSource(
            source_path, csv_member, limits=limits, archive=archive
        )
        self.source_sha256 = source_sha256

    def convert(
        self, *, staged_path: Path, staging_dir: Path
    ) -> CsvPipelineResult:
        """Write one staged Parquet after global analysis and validation."""
        with self.source.open_archive() as archive:
            source = ReopenableCsvSource(
                self.source.source_path,
                self.source.member_name,
                limits=self.source.limits,
                archive=archive,
            )
            fingerprint = self.source_sha256 or archive_fingerprint(
                source.source_path, archive
            )
            return self._convert_source(
                source, fingerprint, staged_path, staging_dir
            )

    @staticmethod
    def _convert_source(
        source: ReopenableCsvSource,
        fingerprint: str,
        staged_path: Path,
        staging_dir: Path,
    ) -> CsvPipelineResult:
        """Apply the exact-text contract to one stable bounded member."""
        from .inference import build_schema
        from .writer import write_parquet

        plan, utf8_source, analysis = _analyse_located(source, staging_dir)
        schema = build_schema(analysis)
        schema = schema.with_metadata(
            {
                **(schema.metadata or {}),
                SOURCE_ARCHIVE_KEY: source.source_path.name.encode('utf-8'),
                SOURCE_ARCHIVE_SHA256_KEY: fingerprint.encode('ascii'),
                SOURCE_MEMBER_KEY: source.member_name.encode('utf-8'),
                SOURCE_ENCODING_KEY: plan.encoding.encode('ascii'),
            }
        )
        return write_parquet(
            source,
            utf8_source,
            plan,
            staged_path,
            analysis,
            schema,
        )


def _analyse_located(
    source: ReopenableCsvSource, staging_dir: Path
) -> tuple[EncodingPlan, Path | None, CsvAnalysis]:
    """Analyse one member and locate any content defect in it."""
    from .inference import analyse_csv

    try:
        plan = detect_encoding(source)
        utf8_source = prepare_utf8_source(source, plan, staging_dir)
        return plan, utf8_source, analyse_csv(source, utf8_source, plan)
    except CvmContentError as error:
        located = error.located(source.source_path.name, source.member_name)
        if located is error:
            raise
        raise located from error
