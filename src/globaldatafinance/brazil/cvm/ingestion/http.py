"""Async HTTP download adapter for CVM ZIP files."""

import asyncio
from collections.abc import Sequence
from concurrent.futures import Executor, ThreadPoolExecutor
from functools import partial
from pathlib import Path

from ....core import RetryStrategy, SimpleProgressBar, get_logger
from ....core.archive_safety import ArchiveSafetyLimits
from ....core.config import PathSafetySettings
from ....macro_infra import RequestsAdapter
from .content_defects import ArchiveDefectCVM
from .destination_io import (
    capture_download_destination,
    remove_owned_staging_file,
)
from .download_extraction import ParquetExtractor, resolve_parquet_extractor
from .download_finalization import (
    finalize_downloaded_file,
    run_download_finalizer,
)
from .download_paths import build_download_target_path
from .download_transfer import stage_zip_download, transfer_with_retry
from .download_validation import (
    inspect_downloaded_archive,
    validate_download_options,
)
from .models import (
    DownloadFailureCVM,
    DownloadResultCVM,
    FailureKind,
    StagedDownloadCVM,
)

logger = get_logger(__name__)

DownloadTaskCVM = tuple[str, str, str, str]


class CvmDownloadAdapter:
    """Download CVM ZIP files with retry, integrity checks, and extraction."""

    def __init__(
        self,
        file_extractor_repository: ParquetExtractor | None,
        max_concurrent: int = 10,
        chunk_size: int = 8192,
        timeout: float = 180.0,
        max_retries: int = 5,
        initial_backoff: float = 1.0,
        max_backoff: float = 120.0,
        backoff_multiplier: float = 2.0,
        http2: bool = True,
        automatic_extractor: bool = False,
        user_agent: str | None = None,
        follow_redirects: bool = True,
        archive_limits: ArchiveSafetyLimits | None = None,
        allowed_unc_roots: Sequence[str] | None = None,
        max_retry_after: float = 300.0,
    ):
        """Initialize the adapter and preserve httpx defaults.

        ``max_retry_after`` bounds the wait the adapter accepts from a
        ``Retry-After`` header before another attempt. A longer request ends
        the attempts and returns the network failure with the server value,
        so the caller can reschedule without retrying early.
        """
        validate_download_options(
            max_concurrent, chunk_size, max_retries, max_retry_after
        )
        self.file_extractor_repository = file_extractor_repository
        self.max_concurrent = max_concurrent
        self.chunk_size = chunk_size
        self.max_retries = max_retries
        self.max_retry_after = float(max_retry_after)
        self.automatic_extractor = automatic_extractor
        if archive_limits is None:
            archive_limits = ArchiveSafetyLimits.from_environment()
        self.archive_limits = archive_limits
        self.allowed_unc_roots = PathSafetySettings.resolve_allowed_unc_roots(
            allowed_unc_roots
        )
        headers = None if user_agent is None else {'User-Agent': user_agent}
        self.requests_adapter = RequestsAdapter(
            timeout=timeout,
            http2=http2,
            verify=True,
            max_redirects=5,
            follow_redirects=follow_redirects,
            allow_cross_origin_redirects=False,
            default_headers=headers,
        )
        self.retry_strategy = RetryStrategy(
            initial_backoff=initial_backoff,
            max_backoff=max_backoff,
            multiplier=backoff_multiplier,
        )

    def download_docs(
        self,
        tasks: list[DownloadTaskCVM],
        *,
        automatic_extractor: bool | None = None,
    ) -> DownloadResultCVM:
        """Synchronously download documents using an owned event loop."""
        return asyncio.run(
            self.async_download_docs(
                tasks, automatic_extractor=automatic_extractor
            )
        )

    async def async_download_docs(
        self,
        tasks: list[DownloadTaskCVM],
        *,
        automatic_extractor: bool | None = None,
    ) -> DownloadResultCVM:
        """Asynchronously download documents in the current event loop."""
        if automatic_extractor is None:
            automatic_extractor = self.automatic_extractor
        if not isinstance(automatic_extractor, bool):
            raise TypeError('automatic_extractor must be a boolean')

        result, total_files = DownloadResultCVM(), len(tasks)

        if total_files == 0:
            logger.warning('No files to download')
            return result

        logger.info(
            'Starting async download of %d files with %d concurrent downloads',
            total_files,
            self.max_concurrent,
        )

        await self._run_downloads(
            tasks, result, automatic_extractor=automatic_extractor
        )

        logger.info(
            'Download completed: %d successful, %d errors',
            result.success_count_downloads,
            result.error_count_downloads,
        )

        return result

    async def _run_downloads(
        self,
        tasks: list[DownloadTaskCVM],
        result: DownloadResultCVM,
        *,
        automatic_extractor: bool = False,
    ) -> None:
        """Execute async downloads with concurrency control."""
        progress_bar = SimpleProgressBar(
            total=len(tasks), desc='Downloading (async)'
        )
        semaphore = asyncio.Semaphore(self.max_concurrent)
        finalization_lock = asyncio.Lock()
        executor = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix='cvm-finalizer',
        )

        async def download_with_semaphore(task: DownloadTaskCVM) -> None:
            async with semaphore:
                url, doc_name, year, dest_path = task
                await self._download_and_extract(
                    url,
                    dest_path,
                    doc_name,
                    year,
                    result,
                    progress_bar,
                    automatic_extractor=automatic_extractor,
                    executor=executor,
                    finalization_lock=finalization_lock,
                )

        download_tasks = [
            asyncio.create_task(download_with_semaphore(task))
            for task in tasks
        ]
        try:
            await asyncio.gather(*download_tasks)
        except BaseException:
            for task in download_tasks:
                task.cancel()
            await asyncio.gather(*download_tasks, return_exceptions=True)
            raise
        finally:
            progress_bar.close()
            executor.shutdown(wait=True, cancel_futures=True)

    async def _download_and_extract(
        self,
        url: str,
        dest_path: str,
        doc_name: str,
        year: str,
        result: DownloadResultCVM,
        progress_bar: SimpleProgressBar,
        *,
        automatic_extractor: bool = False,
        executor: Executor | None = None,
        finalization_lock: asyncio.Lock | None = None,
    ) -> None:
        """Download one archive and record its outcome in the result.

        Every failure of this item, including a security rejection, becomes
        a classified entry so that one item never hides the others.
        Cancellation still propagates.
        """
        document_key = f'{doc_name}_{year}'
        try:
            filepath = str(
                build_download_target_path(
                    url,
                    dest_path,
                    allowed_unc_roots=self.allowed_unc_roots,
                )
            )
            await self._process_downloaded_file(
                url,
                filepath,
                dest_path,
                doc_name,
                year,
                result,
                automatic_extractor=automatic_extractor,
                executor=executor,
                finalization_lock=finalization_lock,
            )
        except Exception as error:
            logger.exception('Download of %s failed locally', document_key)
            result.add_failure(
                document_key,
                DownloadFailureCVM(
                    kind=FailureKind.LOCAL,
                    message=f'{type(error).__name__}: {error}',
                ),
            )
        finally:
            progress_bar.update(1)

    async def _process_downloaded_file(
        self,
        url: str,
        filepath: str,
        dest_path: str,
        doc_name: str,
        year: str,
        result: DownloadResultCVM,
        *,
        automatic_extractor: bool = False,
        executor: Executor | None = None,
        finalization_lock: asyncio.Lock | None = None,
    ) -> None:
        destination_snapshot = capture_download_destination(
            Path(filepath).parent
        )
        outcome = await self._download_with_retry(
            url, filepath, doc_name, year
        )
        document_key = f'{doc_name}_{year}'

        if isinstance(outcome, DownloadFailureCVM):
            result.add_failure(document_key, outcome)
            return
        if destination_snapshot.identity is None:
            destination_snapshot = capture_download_destination(
                destination_snapshot.path
            )
        cleanup_staging = partial(
            remove_owned_staging_file, destination=destination_snapshot
        )
        staging_path = outcome.path or Path(filepath)
        owns_staging = outcome.path is not None and staging_path != Path(
            filepath
        )
        worker_executor = executor
        owns_executor = worker_executor is None

        try:
            if worker_executor is None:
                worker_executor = ThreadPoolExecutor(
                    max_workers=1,
                    thread_name_prefix='cvm-finalizer',
                )
            if finalization_lock is None:
                finalization_lock = asyncio.Lock()
            file_extractor_repository = (
                resolve_parquet_extractor(
                    self.file_extractor_repository,
                    archive_limits=self.archive_limits,
                    allowed_unc_roots=self.allowed_unc_roots,
                )
                if automatic_extractor
                else None
            )
            finalization_result = await run_download_finalizer(
                worker_executor,
                finalization_lock,
                partial(
                    finalize_downloaded_file,
                    staging_path,
                    Path(filepath),
                    dest_path,
                    doc_name,
                    year,
                    automatic_extractor=automatic_extractor,
                    file_extractor_repository=file_extractor_repository,
                    inspect_file=self._inspect_downloaded_file,
                    cleanup_file=cleanup_staging,
                    allowed_unc_roots=self.allowed_unc_roots,
                    archive_limits=self.archive_limits,
                    expected_destination=destination_snapshot,
                    transfer_complete=outcome.transfer_complete,
                ),
            )
        except BaseException:
            if owns_staging:
                cleanup_staging(str(staging_path))
            raise
        finally:
            if owns_executor and worker_executor is not None:
                worker_executor.shutdown(wait=True, cancel_futures=True)

        if finalization_result.failure is None:
            result.add_success_downloads(document_key)
            return
        result.add_failure(document_key, finalization_result.failure)

    async def _download_with_retry(
        self,
        url: str,
        filepath: str,
        doc_name: str,
        year: str,
    ) -> StagedDownloadCVM | DownloadFailureCVM:
        """Transfer one archive, honoring ``Retry-After`` between attempts.

        With ``max_retries=0`` the first failure returns immediately, without
        any wait, and carries the server-requested wait for the caller.
        """
        return await transfer_with_retry(
            self._stream_download,
            url,
            filepath,
            f'{doc_name}_{year}',
            max_retries=self.max_retries,
            max_retry_after=self.max_retry_after,
            strategy=self.retry_strategy,
            timeout=self.requests_adapter.timeout,
        )

    async def _stream_download(
        self, url: str, filepath: str
    ) -> StagedDownloadCVM:
        """Stage one response and reject a body without a ZIP signature."""
        return await stage_zip_download(
            self.requests_adapter,
            url,
            filepath,
            chunk_size=self.chunk_size,
            max_bytes=self.archive_limits.max_archive_bytes,
        )

    def _inspect_downloaded_file(
        self, filepath: str
    ) -> ArchiveDefectCVM | None:
        return inspect_downloaded_archive(filepath, limits=self.archive_limits)
