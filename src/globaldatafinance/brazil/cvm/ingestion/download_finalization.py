"""Synchronous validation, promotion, and extraction for one CVM download."""

import asyncio
from collections.abc import Callable, Sequence
from concurrent.futures import Executor, Future
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Protocol

from ....core import get_logger
from ....core.archive_safety import ArchiveSafetyLimits
from ....macro_exceptions import (
    ExtractionError,
    NetworkError,
    PathIsNotDirectoryError,
)
from ....macro_infra.transactional_publication.durability import (
    sync_directory,
    sync_file,
)
from .content_defects import ArchiveDefectCVM
from .destination_io import (
    DestinationFileOperationsCVM,
    DownloadDestinationSnapshot,
    assert_download_destination_unchanged,
)
from .download_extraction import ParquetExtractor, extract_downloaded_file
from .models import DownloadFailureCVM, FailureKind
from .write_ownership import exclusive_destination

logger = get_logger(__name__)
_FINALIZER_POLL_INTERVAL = 0.005


class _DownloadedFileInspector(Protocol):
    """Inspect a staged archive without changing its contents."""

    def __call__(self, filepath: str) -> ArchiveDefectCVM | None:
        """Return the archive defect, or ``None`` for a valid archive."""


@dataclass(frozen=True)
class DownloadFinalizationResultCVM:
    """One completed download finalization result for loop-side aggregation."""

    succeeded: bool
    failure: DownloadFailureCVM | None = None

    def __post_init__(self) -> None:
        """Require a failure exactly when the finalization did not succeed."""
        if self.succeeded == (self.failure is not None):
            raise ValueError(
                'A finalization result needs a failure exactly when it fails'
            )


async def _wait_for_finalizer(
    worker: Future[DownloadFinalizationResultCVM],
) -> DownloadFinalizationResultCVM:
    """Wait without requiring a worker thread to wake the event loop."""
    while not worker.done():
        await asyncio.sleep(_FINALIZER_POLL_INTERVAL)
    return worker.result()


async def run_download_finalizer(
    executor: Executor,
    finalization_lock: asyncio.Lock,
    finalizer: Callable[[], DownloadFinalizationResultCVM],
) -> DownloadFinalizationResultCVM:
    """Run blocking finalization while keeping cancellation write-safe."""
    async with finalization_lock:
        worker = executor.submit(finalizer)
        try:
            return await _wait_for_finalizer(worker)
        except asyncio.CancelledError:
            while not worker.done():
                try:
                    await asyncio.sleep(_FINALIZER_POLL_INTERVAL)
                except asyncio.CancelledError:
                    continue
            raise


def finalize_downloaded_file(
    staging_path: Path,
    final_path: Path,
    dest_path: str,
    doc_name: str,
    year: str,
    *,
    automatic_extractor: bool,
    file_extractor_repository: ParquetExtractor | None,
    inspect_file: _DownloadedFileInspector,
    cleanup_file: Callable[[str], None],
    allowed_unc_roots: Sequence[str] | None = None,
    archive_limits: ArchiveSafetyLimits | None = None,
    expected_destination: DownloadDestinationSnapshot | None = None,
    transfer_complete: bool = False,
) -> DownloadFinalizationResultCVM:
    """Own the destination before publishing or extracting a staged ZIP.

    ``transfer_complete`` states that an HTTP 200 response with a matched
    ``Content-Length`` delivered the archive. Without that proof, an archive
    defect found before every member CRC matched is a network failure.
    """
    try:
        with exclusive_destination(
            dest_path,
            allowed_unc_roots=allowed_unc_roots,
            expected_destination=expected_destination,
        ) as operations:
            return _finalize_owned_download(
                staging_path,
                final_path,
                doc_name,
                year,
                automatic_extractor=automatic_extractor,
                file_extractor_repository=file_extractor_repository,
                inspect_file=inspect_file,
                cleanup_file=cleanup_file,
                archive_limits=archive_limits,
                operations=operations,
                transfer_complete=transfer_complete,
            )
    except (ExtractionError, PathIsNotDirectoryError, OSError) as error:
        logger.error(
            'Failed to finalize %s_%s: %s',
            doc_name,
            year,
            error,
            exc_info=True,
        )
        if staging_path != final_path:
            cleanup_file(str(staging_path))
        return DownloadFinalizationResultCVM(
            succeeded=False,
            failure=DownloadFailureCVM(
                kind=FailureKind.LOCAL, message=str(error)
            ),
        )


def _finalize_owned_download(
    staging_path: Path,
    final_path: Path,
    doc_name: str,
    year: str,
    *,
    automatic_extractor: bool,
    file_extractor_repository: ParquetExtractor | None,
    inspect_file: _DownloadedFileInspector,
    cleanup_file: Callable[[str], None],
    archive_limits: ArchiveSafetyLimits | None,
    operations: DestinationFileOperationsCVM,
    transfer_complete: bool,
) -> DownloadFinalizationResultCVM:
    """Validate and publish one ZIP while holding its destination lease.

    An archive whose own bytes are defective is still promoted to its final
    name, so the caller can retain it as evidence, but it is never
    extracted.
    """
    document_key = f'{doc_name}_{year}'
    extract: Callable[[], DownloadFailureCVM | None] | None = None
    if automatic_extractor:
        if file_extractor_repository is None:
            raise RuntimeError(
                'Automatic extraction requires a CVM Parquet extractor'
            )
        extract = partial(
            extract_downloaded_file,
            file_extractor_repository=file_extractor_repository,
            filepath=str(final_path),
            dest_path=str(operations.snapshot.path),
            doc_name=doc_name,
            year=year,
            archive_limits=archive_limits,
        )
    promoted = False
    owns_staging = staging_path != final_path
    content_failure: DownloadFailureCVM | None = None

    try:
        defect = inspect_file(str(staging_path))
        if defect is not None:
            if not (defect.integrity_proven or transfer_complete):
                return DownloadFinalizationResultCVM(
                    succeeded=False,
                    failure=_unproven_defect_failure(document_key, defect),
                )
            content_failure = DownloadFailureCVM(
                kind=FailureKind.CONTENT,
                message=defect.content_message(final_path.name),
                member=defect.member,
            )
            logger.error(
                'Downloaded archive for %s has a content defect; keeping it '
                'without extraction: %s',
                document_key,
                content_failure.message,
            )

        try:
            assert_download_destination_unchanged(
                final_path.parent.resolve(), operations.snapshot
            )
            sync_file(operations, staging_path)
            operations.replace(staging_path, final_path)
            sync_directory(operations, final_path.parent)
        except OSError as promotion_error:
            logger.error(
                'Failed to promote downloaded file for %s: %s',
                document_key,
                promotion_error,
                exc_info=True,
            )
            return DownloadFinalizationResultCVM(
                succeeded=False,
                failure=DownloadFailureCVM(
                    kind=FailureKind.LOCAL,
                    message=(
                        'Downloaded file promotion failed: '
                        f'{type(promotion_error).__name__}: {promotion_error}'
                    ),
                ),
            )

        promoted = True
    finally:
        if owns_staging and not promoted:
            cleanup_file(str(staging_path))

    assert_download_destination_unchanged(
        final_path.parent.resolve(), operations.snapshot
    )
    if content_failure is not None:
        return DownloadFinalizationResultCVM(
            succeeded=False, failure=content_failure
        )
    if extract is not None:
        extraction_failure = extract()
        assert_download_destination_unchanged(
            final_path.parent.resolve(), operations.snapshot
        )
        if extraction_failure is not None:
            return DownloadFinalizationResultCVM(
                succeeded=False,
                failure=extraction_failure,
            )
        return DownloadFinalizationResultCVM(succeeded=True)

    logger.info('✓ Downloaded %s (extraction disabled)', document_key)
    return DownloadFinalizationResultCVM(succeeded=True)


def _unproven_defect_failure(
    document_key: str, defect: ArchiveDefectCVM
) -> DownloadFailureCVM:
    """Report an archive defect as network when completeness is unproven."""
    error = NetworkError(
        document_key,
        'Downloaded archive is invalid and no HTTP 200 response with a '
        f'matching Content-Length proves a complete transfer: {defect.reason}',
    )
    logger.error('%s', error)
    return DownloadFailureCVM(
        kind=FailureKind.NETWORK,
        message=f'{type(error).__name__}: {error}',
    )
