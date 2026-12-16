"""Transfer one CVM archive into staging, retrying failed attempts."""

import asyncio
import errno
import os
import stat
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

import httpx

from ....core import RetryStrategy, get_logger
from ....macro_infra import RequestsAdapter
from ....macro_infra.http_safety import declared_content_length
from .destination_io import (
    capture_download_destination,
    remove_owned_staging_file,
)
from .http_retry import (
    UnexpectedResponseBodyError,
    classify_download_error,
    requested_wait,
    transfer_failure,
)
from .models import DownloadFailureCVM, FailureKind, StagedDownloadCVM

logger = get_logger(__name__)

ZIP_SIGNATURES = (b'PK\x03\x04', b'PK\x05\x06')
StageDownload = Callable[[str, str], Awaitable[StagedDownloadCVM]]


@dataclass
class _TransferEvidence:
    """Facts about the accepted response of one transfer attempt."""

    status_code: int | None = None
    declared_length: int | None = None

    def observe(self, response: httpx.Response) -> None:
        """Record the status and declared length of an accepted response."""
        self.status_code = response.status_code
        self.declared_length = declared_content_length(response.headers)

    @property
    def complete(self) -> bool:
        """Return whether HTTP 200 and a verified length prove the transfer.

        The shared adapter already rejects a body whose size differs from a
        valid ``Content-Length``, so a declared length here was matched.
        """
        return self.status_code == 200 and self.declared_length is not None


def _read_signature(path: Path) -> bytes:
    """Read the leading ZIP bytes of the staged regular file only.

    The open neither follows a replacement alias nor waits on a special
    file; anything other than a regular file is a local failure.
    """
    flags = (
        os.O_RDONLY
        | getattr(os, 'O_BINARY', 0)
        | getattr(os, 'O_NOFOLLOW', 0)
        | getattr(os, 'O_NONBLOCK', 0)
    )
    descriptor = os.open(path, flags)
    with os.fdopen(descriptor, 'rb') as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise OSError(
                errno.EINVAL, 'Staged download is not a regular file'
            )
        return handle.read(len(ZIP_SIGNATURES[0]))


async def stage_zip_download(
    requests_adapter: RequestsAdapter,
    url: str,
    filepath: str,
    *,
    chunk_size: int,
    max_bytes: int,
) -> StagedDownloadCVM:
    """Stage one response and reject a body without a ZIP signature."""
    destination = capture_download_destination(Path(filepath).parent)
    evidence = _TransferEvidence()
    staging_path = await requests_adapter.async_download_to_staging_file(
        url=url,
        output_path=filepath,
        chunk_size=chunk_size,
        max_bytes=max_bytes,
        response_observer=evidence.observe,
    )
    try:
        signature = _read_signature(staging_path)
    except BaseException:
        remove_owned_staging_file(str(staging_path), destination=destination)
        raise
    if signature not in ZIP_SIGNATURES:
        remove_owned_staging_file(str(staging_path), destination=destination)
        raise UnexpectedResponseBodyError(
            f'HTTP {evidence.status_code} response body is not a ZIP archive'
        )
    return StagedDownloadCVM(
        path=staging_path, transfer_complete=evidence.complete
    )


async def transfer_with_retry(
    stage: StageDownload,
    url: str,
    filepath: str,
    key: str,
    *,
    max_retries: int,
    max_retry_after: float,
    strategy: RetryStrategy,
    timeout: float,
) -> StagedDownloadCVM | DownloadFailureCVM:
    """Transfer one archive, honoring ``Retry-After`` between attempts.

    With ``max_retries=0`` the first failure returns immediately, without
    any wait, and carries the server-requested wait for the caller.
    """
    last_error: Exception | None = None

    for attempt in range(max_retries + 1):
        if attempt > 0:
            delay = _retry_delay(strategy, attempt, last_error)
            logger.info(
                'Retry %d/%d for %s after %.1fs',
                attempt,
                max_retries,
                key,
                delay,
            )
            await asyncio.sleep(delay)
        try:
            return await stage(url, filepath)
        except Exception as error:
            last_error, retryable = classify_download_error(
                error, key, timeout, strategy
            )
            if not (
                retryable
                and attempt < max_retries
                and _accepts_requested_wait(last_error, max_retry_after)
            ):
                logger.error(
                    'Download failed for %s: %s: %s',
                    key,
                    type(last_error).__name__,
                    last_error,
                    exc_info=True,
                )
                break

            logger.warning(
                'Download error for %s (attempt %d/%d): %s',
                key,
                attempt + 1,
                max_retries + 1,
                last_error,
            )

    if last_error is None:
        return DownloadFailureCVM(
            kind=FailureKind.LOCAL, message='Unknown error'
        )
    return transfer_failure(last_error)


def _accepts_requested_wait(error: Exception, limit: float) -> bool:
    """Refuse to retry before a server-requested wait above the limit."""
    wait = requested_wait(error)
    if wait is None or wait <= limit:
        return True
    logger.warning(
        'Server requested %.0fs before another attempt, above the %.0fs '
        'limit; returning the failure without retrying early',
        wait,
        limit,
    )
    return False


def _retry_delay(
    strategy: RetryStrategy, attempt: int, error: Exception | None
) -> float:
    """Wait the larger of the backoff and the server-requested delay."""
    backoff = strategy.calculate_backoff(attempt - 1)
    wait = requested_wait(error) if error is not None else None
    return backoff if wait is None else max(backoff, wait)
