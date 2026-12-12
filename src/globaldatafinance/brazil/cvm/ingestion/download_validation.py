"""Validation helpers for CVM downloaded files."""

import lzma
import zipfile
import zlib
from pathlib import Path

from ....core import get_logger
from ....core.archive_safety import (
    ArchiveByteBudget,
    ArchiveSafetyLimits,
    open_limited_zip_member,
    validate_zip_archive,
)
from ....macro_exceptions import CorruptedZipError
from .content_defects import ArchiveDefectCVM, describe_error
from .parquet_validation import validate_parquet_data

logger = get_logger(__name__)

_CRC_READ_BYTES = 64 * 1024
_DECOMPRESSION_ERRORS = (
    zipfile.BadZipFile,
    zlib.error,
    lzma.LZMAError,
    EOFError,
    NotImplementedError,
)


def inspect_downloaded_archive(
    filepath: str,
    *,
    limits: ArchiveSafetyLimits | None = None,
) -> ArchiveDefectCVM | None:
    """Return the archive defect of one downloaded ZIP, or ``None``.

    Every member CRC is verified through bounded streams before CSV presence
    is checked, so only that last defect proves that the bytes arrived
    whole. Filesystem failures propagate as ``OSError`` because they are
    local rather than defects of the downloaded bytes.
    """
    resolved = limits or ArchiveSafetyLimits.from_environment()
    try:
        archive = zipfile.ZipFile(filepath, 'r')
    except (zipfile.BadZipFile, UnicodeDecodeError) as error:
        logger.exception('Downloaded ZIP cannot be opened: %s', filepath)
        return ArchiveDefectCVM(
            reason=f'ZIP archive cannot be opened: {describe_error(error)}'
        )
    with archive:
        try:
            infos = validate_zip_archive(filepath, archive, limits=resolved)
        except CorruptedZipError as error:
            if isinstance(error.__cause__, OSError):
                raise
            logger.exception('Downloaded ZIP violates the archive policy')
            return ArchiveDefectCVM(
                reason=error.raw_message, member=error.member
            )
        if not infos:
            return ArchiveDefectCVM(reason='ZIP archive has no members')
        defect = _verify_member_crcs(filepath, archive, infos, resolved)
        if defect is not None:
            return defect
        if not any(
            not info.is_dir() and info.filename.lower().endswith('.csv')
            for info in infos
        ):
            return ArchiveDefectCVM(
                reason='ZIP archive has no CSV member', integrity_proven=True
            )
    logger.debug('File validation passed: %s', filepath)
    return None


def _verify_member_crcs(
    filepath: str,
    archive: zipfile.ZipFile,
    infos: list[zipfile.ZipInfo],
    limits: ArchiveSafetyLimits,
) -> ArchiveDefectCVM | None:
    """Verify every member CRC under one shared decompressed-byte budget."""
    budget = ArchiveByteBudget(
        max_total_bytes=limits.max_total_uncompressed_bytes
    )
    for info in infos:
        if info.is_dir():
            continue
        try:
            with open_limited_zip_member(
                archive,
                info.filename,
                archive_path=filepath,
                limits=limits,
                byte_budget=budget,
            ) as member:
                while member.read1(_CRC_READ_BYTES):
                    pass
        except CorruptedZipError as error:
            logger.exception('Downloaded ZIP member exceeds a limit')
            return ArchiveDefectCVM(
                reason=error.raw_message, member=error.member
            )
        except _DECOMPRESSION_ERRORS as error:
            logger.exception(
                'Downloaded ZIP member %r failed CRC validation',
                info.filename,
            )
            return ArchiveDefectCVM(
                reason=f'CRC validation failed: {describe_error(error)}',
                member=info.filename,
            )
    return None


def validate_parquet_files(
    parquet_files: list[Path],
    doc_name: str,
    year: str,
    *,
    expected_archive_sha256: str | None = None,
    expected_members: dict[Path, str] | None = None,
) -> bool:
    """Validate that Parquet files are readable and contain data."""
    import pyarrow.parquet as pq

    try:
        files = list(parquet_files)
    except (OSError, RuntimeError, TypeError) as error:
        logger.error(
            'Unable to enumerate parquet files for %s_%s: %s',
            doc_name,
            year,
            error,
            exc_info=True,
        )
        return False

    if not files:
        logger.error(
            'No parquet files were provided for %s_%s', doc_name, year
        )
        return False

    valid_files = 0
    for parquet_file in files:
        try:
            file_size = parquet_file.stat().st_size
            if file_size == 0:
                logger.error(
                    'Empty parquet file (0 bytes): %s for %s_%s',
                    parquet_file,
                    doc_name,
                    year,
                )
                return False

            with pq.ParquetFile(
                parquet_file, page_checksum_verification=True
            ) as parquet:
                if expected_archive_sha256 is not None:
                    metadata_map = parquet.schema_arrow.metadata or {}
                    if metadata_map.get(
                        b'cvm.source-archive-sha256'
                    ) != expected_archive_sha256.encode(
                        'ascii'
                    ) or metadata_map.get(b'cvm.source-member') != (
                        expected_members or {}
                    )[parquet_file].encode('utf-8'):
                        raise ValueError(
                            'Parquet does not match its CVM source'
                        )
                parquet_metadata = parquet.metadata
                if (
                    parquet_metadata is None
                    or parquet_metadata.num_columns == 0
                ):
                    logger.error(
                        'Parquet has no usable metadata or columns: '
                        '%s for %s_%s',
                        parquet_file,
                        doc_name,
                        year,
                    )
                    return False
                validate_parquet_data(parquet, parquet_metadata.num_rows)

            valid_files += 1
            logger.debug(
                'Parquet validated: %s (%d rows, %d bytes)',
                parquet_file.name,
                parquet_metadata.num_rows,
                file_size,
            )

        except (OSError, ValueError) as error:
            logger.error(
                'Invalid parquet %s for %s_%s: %s: %s',
                parquet_file,
                doc_name,
                year,
                type(error).__name__,
                error,
                exc_info=True,
            )
            return False

    logger.info(
        'All %d parquet files validated for %s_%s',
        valid_files,
        doc_name,
        year,
    )
    return True


def validate_download_options(
    max_concurrent: int,
    chunk_size: int,
    max_retries: int,
    max_retry_after: float = 300.0,
) -> None:
    """Reject configurations that cannot execute bounded download attempts."""
    for name, value, minimum in (
        ('max_concurrent', max_concurrent, 1),
        ('chunk_size', chunk_size, 1),
        ('max_retries', max_retries, 0),
    ):
        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or value < minimum
        ):
            raise ValueError(f'{name} must be an integer >= {minimum}')
    if (
        isinstance(max_retry_after, bool)
        or not isinstance(max_retry_after, (int, float))
        or not 0 < max_retry_after < float('inf')
    ):
        raise ValueError('max_retry_after must be a finite number > 0')
