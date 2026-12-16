"""Validation helpers for CVM downloaded files."""

import importlib
import os
import zipfile
import zlib
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO

from ....core import get_logger
from ....core.archive_safety import (
    ArchiveByteBudget,
    ArchiveSafetyLimits,
    open_limited_zip_member,
    validate_zip_archive,
)
from ....macro_exceptions import CorruptedZipError
from .content_defects import ArchiveDefectCVM, describe_error
from .parquet_metadata import SOURCE_ARCHIVE_SHA256_KEY, SOURCE_MEMBER_KEY
from .parquet_validation import validate_parquet_data

if TYPE_CHECKING:
    from pyarrow.parquet import ParquetFile

logger = get_logger(__name__)

_CRC_READ_BYTES = 64 * 1024


def _decompression_errors() -> tuple[type[Exception], ...]:
    """Return the decompression error types available in this Python.

    LZMA and Zstandard are optional in CPython builds. Without one,
    ``zipfile`` raises ``RuntimeError`` for such a member, which stays a
    local limitation rather than an archive defect.
    """
    errors: list[type[Exception]] = [
        zipfile.BadZipFile,
        zlib.error,
        EOFError,
        NotImplementedError,
    ]
    for module_name, error_name in (
        ('lzma', 'LZMAError'),
        ('compression.zstd', 'ZstdError'),
    ):
        try:
            module = importlib.import_module(module_name)
        except ImportError:
            continue
        errors.append(getattr(module, error_name))
    return tuple(errors)


_MEMBER_READ_ERRORS: tuple[type[Exception], ...] = (
    *_decompression_errors(),
    OSError,
    UnicodeDecodeError,
)


class _AuditedArchiveFile:
    """Read one archive file for ``zipfile`` and keep the file's first failure.

    ``zipfile`` reports some read or seek failures of the file as a bad
    archive and discards others, so the evidence that a failure was local
    is kept here. A position before the start or past the end of the file
    is a request of the ZIP parser for malformed bytes; it fails without
    reaching the disk and is not recorded.
    """

    def __init__(self, file: BinaryIO) -> None:
        self._file = file
        self._size = os.fstat(file.fileno()).st_size
        self._failure: OSError | None = None

    def read(self, size: int = -1, /) -> bytes:
        with self._recorded():
            return self._file.read(size)

    def seek(self, offset: int, whence: int = os.SEEK_SET, /) -> int:
        if whence == os.SEEK_CUR:
            offset += self.tell()
        elif whence == os.SEEK_END:
            offset += self._size
        if offset < 0:
            raise OSError('ZIP offset before the start of the file')
        if offset > self._size:
            raise OSError('ZIP offset past the end of the file')
        with self._recorded():
            return self._file.seek(offset)

    def tell(self) -> int:
        with self._recorded():
            return self._file.tell()

    def seekable(self) -> bool:
        return self._file.seekable()

    def raise_failure(self) -> None:
        """Raise the first read or seek failure of the file, if any."""
        if self._failure is not None:
            raise self._failure

    @contextmanager
    def _recorded(self) -> Iterator[None]:
        try:
            yield
        except OSError as error:
            if self._failure is None:
                self._failure = error
            raise


def inspect_downloaded_archive(
    filepath: str,
    *,
    limits: ArchiveSafetyLimits | None = None,
) -> ArchiveDefectCVM | None:
    """Return the archive defect of one downloaded ZIP, or ``None``.

    Every member CRC is verified through bounded streams before CSV presence
    is checked. A failed read or seek of the file itself propagates as
    ``OSError``, even when ``zipfile`` reports it as a bad archive or
    discards it, because it is local rather than a defect of the bytes.
    """
    resolved = limits or ArchiveSafetyLimits.from_environment()
    with Path(filepath).open('rb') as file:
        source = _AuditedArchiveFile(file)
        defect = _archive_defect(filepath, source, resolved)
        source.raise_failure()
    if defect is None:
        logger.debug('File validation passed: %s', filepath)
    return defect


def _archive_defect(
    filepath: str,
    source: _AuditedArchiveFile,
    limits: ArchiveSafetyLimits,
) -> ArchiveDefectCVM | None:
    """Inspect one archive read through ``source``."""
    try:
        archive = zipfile.ZipFile(source)
    except (zipfile.BadZipFile, UnicodeDecodeError) as error:
        source.raise_failure()
        logger.exception('Downloaded ZIP cannot be opened: %s', filepath)
        return ArchiveDefectCVM(
            reason=f'ZIP archive cannot be opened: {describe_error(error)}'
        )
    with archive:
        try:
            infos = validate_zip_archive(filepath, archive, limits=limits)
        except CorruptedZipError as error:
            if isinstance(error.__cause__, OSError):
                raise
            logger.exception('Downloaded ZIP violates the archive policy')
            return ArchiveDefectCVM(
                reason=error.raw_message, member=error.member
            )
        if not infos:
            return ArchiveDefectCVM(reason='ZIP archive has no members')
        defect = _verify_member_crcs(filepath, source, archive, infos, limits)
        if defect is not None:
            return defect
        if not any(
            not info.is_dir() and info.filename.lower().endswith('.csv')
            for info in infos
        ):
            return ArchiveDefectCVM(reason='ZIP archive has no CSV member')
    return None


def _verify_member_crcs(
    filepath: str,
    source: _AuditedArchiveFile,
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
        except _MEMBER_READ_ERRORS as error:
            source.raise_failure()
            logger.exception(
                'Downloaded ZIP member %r failed CRC validation',
                info.filename,
            )
            return ArchiveDefectCVM(
                reason=f'CRC validation failed: {describe_error(error)}',
                member=info.filename,
            )
    return None


def _require_cvm_source(
    parquet: 'ParquetFile',
    archive_sha256: str,
    expected_members: dict[Path, str] | None,
    parquet_file: Path,
) -> None:
    """Reject a Parquet whose footer names another CVM archive or member."""
    metadata_map = parquet.schema_arrow.metadata or {}
    if metadata_map.get(SOURCE_ARCHIVE_SHA256_KEY) != archive_sha256.encode(
        'ascii'
    ) or metadata_map.get(SOURCE_MEMBER_KEY) != (expected_members or {})[
        parquet_file
    ].encode('utf-8'):
        raise ValueError('Parquet does not match its CVM source')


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
                    _require_cvm_source(
                        parquet,
                        expected_archive_sha256,
                        expected_members,
                        parquet_file,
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
