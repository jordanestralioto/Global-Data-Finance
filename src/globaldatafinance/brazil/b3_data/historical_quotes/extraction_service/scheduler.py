"""Worker scheduling and concurrency coordination for B3 extraction."""

from __future__ import annotations

import asyncio
from concurrent.futures import (
    Executor,
    Future,
)
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .....core import SimpleProgressBar, get_logger
from ..async_execution import (
    CancellationEvent,
    CancellationSignal,
    CancellationTrigger,
    run_blocking_phase,
)
from ..executors import create_b3_executor, process_pool_failure_message
from ..models import ValidatedCotahistSource
from ..processing import ProcessingModeEnumB3
from ..zip_reader import ZipFileReaderB3
from .process_worker import init_worker, process_source_worker
from .resource_policy import ResourcePolicyB3
from .retry import retry_unpublished_io
from .types import SourceExtractionResult
from .zip_processor import ProcessingCancelledError, ZipProcessorB3

logger = get_logger(__name__)


def _observe_source_result(
    future: asyncio.Future[SourceExtractionResult],
) -> None:
    """Retrieve failures even when cancellation leaves them for shutdown."""
    if not future.cancelled():
        future.exception()


class _ShutdownExecutor(Protocol):
    """Describe the executor surface needed during asynchronous shutdown."""

    def shutdown(self, *, wait: bool, cancel_futures: bool) -> None:
        """Wait for submitted tasks and optionally cancel pending futures."""
        ...


class ExtractionState:
    """Accumulates completed source results and diagnostic error mappings."""

    def __init__(self) -> None:
        """Initialize empty containers for index-ordered results and errors."""
        self.results: dict[int, SourceExtractionResult] = {}
        self.errors: dict[str, str] = {}
        self.effective_backend: str = 'thread'
        self.effective_worker_limit: int = 1


@dataclass(frozen=True)
class _SourceRun:
    """Inputs shared by every source submitted during one scheduling run."""

    sources: list[str]
    target_tpmerc_codes: set[str]
    staging_dir: Path
    executor: Executor
    cancel_event: CancellationEvent | None
    use_processes: bool
    worker_limit: int
    source_descriptors: dict[str, ValidatedCotahistSource] | None
    all_markets: bool
    schema_metadata: dict[bytes, bytes] | None


class ExtractionSchedulerB3:
    """Schedules extraction tasks across threads or spawned child processes."""

    def __init__(
        self,
        zip_processor: ZipProcessorB3,
        zip_reader: ZipFileReaderB3,
        resource_policy: ResourcePolicyB3,
        *,
        processing_mode: ProcessingModeEnumB3,
        executor_backend: str = 'thread',
    ) -> None:
        """Initialize scheduler with collaborators and execution policy."""
        self.zip_processor = zip_processor
        self.zip_reader = zip_reader
        self.resource_policy = resource_policy
        self.processing_mode = processing_mode
        self.executor_backend = executor_backend

    def _create_executor(
        self,
        source_count: int,
        worker_limit: int,
    ) -> tuple[Executor, CancellationEvent | None, bool]:
        """Instantiate configured thread or process worker executor."""
        return create_b3_executor(
            source_count,
            worker_limit,
            processing_mode=self.processing_mode,
            executor_backend=self.executor_backend,
            initializer=init_worker,
        )

    def _submit_source(
        self,
        executor: Executor,
        source: str,
        target_tpmerc_codes: set[str],
        temp_output: Path,
        *,
        use_processes: bool,
        cancel_event: CancellationSignal | None,
        source_descriptor: ValidatedCotahistSource | None,
        all_markets: bool,
        schema_metadata: dict[bytes, bytes] | None,
    ) -> Future[SourceExtractionResult]:
        """Submit one source extraction task to the active executor."""
        if use_processes:
            return executor.submit(
                process_source_worker,
                source,
                target_tpmerc_codes,
                str(temp_output),
                python_record_limit=self.zip_processor.python_record_limit,
                archive_safety_limits=self.zip_reader.limits,
                source_descriptor=source_descriptor,
                all_markets=all_markets,
                schema_metadata=schema_metadata,
            )
        return executor.submit(
            self._process_source_with_retry,
            source,
            target_tpmerc_codes,
            temp_output,
            source_descriptor,
            all_markets,
            schema_metadata,
            cancel_event,
        )

    def _drain_completed_tasks(
        self,
        active: dict[asyncio.Future[SourceExtractionResult], tuple[int, str]],
        state: ExtractionState,
        progress_bar: SimpleProgressBar,
    ) -> bool:
        """Process finished tasks and record output results or errors.

        Returns:
            True if an error occurred and further admission should stop.
        """
        completed = [task for task in active if task.done()]
        if not completed:
            return False
        admission_stopped = False
        for task in completed:
            index, source = active.pop(task)
            try:
                state.results[index] = task.result()
                self.resource_policy.collect_after_critical_flush()
            except ProcessingCancelledError:
                raise
            except Exception as error:
                logger.exception('B3 source failed: %s', source)
                detail = (
                    process_pool_failure_message(error)
                    if isinstance(error, BrokenProcessPool)
                    else str(error)
                )
                state.errors[Path(source).name] = (
                    f'{type(error).__name__}: {detail}'
                )
                admission_stopped = True
            progress_bar.update()
        return admission_stopped

    @staticmethod
    async def _shutdown_executor(
        executor: _ShutdownExecutor,
        cancel_event: CancellationTrigger | None,
        *,
        cancel_futures: bool,
    ) -> None:
        """Join workers without blocking the calling event loop."""
        if cancel_event is not None:
            cancel_event.set()
        await run_blocking_phase(
            executor.shutdown,
            wait=True,
            cancel_futures=cancel_futures,
        )

    def _process_source_with_retry(
        self,
        source: str,
        target_tpmerc_codes: set[str],
        temp_output: Path,
        source_descriptor: ValidatedCotahistSource | None,
        all_markets: bool,
        schema_metadata: dict[bytes, bytes] | None,
        cancel_event: CancellationSignal | None,
    ) -> SourceExtractionResult:
        """Retry only a transient unpublished source worker operation."""
        processor = ZipProcessorB3(
            self.zip_processor.zip_reader,
            self.zip_processor.parser_factory,
            python_record_limit=self.zip_processor.python_record_limit,
            cancel_event=cancel_event,
        )
        return retry_unpublished_io(
            lambda: processor.process(
                source,
                target_tpmerc_codes,
                temp_output,
                source_descriptor=source_descriptor,
                all_markets=all_markets,
                schema_metadata=schema_metadata,
            )
        )

    async def _admit_sources(
        self,
        run: _SourceRun,
        active: dict[asyncio.Future[SourceExtractionResult], tuple[int, str]],
        next_index: int,
        state: ExtractionState,
    ) -> tuple[int, bool]:
        """Submit sources until the worker limit fills or admission stops.

        Returns:
            The next unsubmitted source index, and whether admission stopped
            because resources did not recover.
        """
        while next_index < len(run.sources) and len(active) < run.worker_limit:
            if not await self.resource_policy.await_admission():
                state.errors['resources'] = (
                    'B3 extraction stopped because resources did not recover'
                )
                return next_index, True
            source = run.sources[next_index]
            submitted = self._submit_source(
                run.executor,
                source,
                run.target_tpmerc_codes,
                run.staging_dir / 'sources' / f'{next_index:05d}.parquet',
                use_processes=run.use_processes,
                cancel_event=run.cancel_event,
                source_descriptor=(
                    run.source_descriptors.get(source)
                    if run.source_descriptors is not None
                    else None
                ),
                all_markets=run.all_markets,
                schema_metadata=run.schema_metadata,
            )
            future = asyncio.wrap_future(submitted)
            future.add_done_callback(_observe_source_result)
            active[future] = (next_index, source)
            next_index += 1
        return next_index, False

    async def run_sources(
        self,
        sources: list[str],
        target_tpmerc_codes: set[str],
        staging_dir: Path,
        *,
        source_descriptors: dict[str, ValidatedCotahistSource] | None = None,
        all_markets: bool = False,
        schema_metadata: dict[bytes, bytes] | None = None,
    ) -> ExtractionState:
        """Schedule at most the current worker limit without eager tasks."""
        state = ExtractionState()
        worker_limit = self.resource_policy.worker_limit(len(sources))
        active: dict[
            asyncio.Future[SourceExtractionResult], tuple[int, str]
        ] = {}
        next_index = 0
        admission_stopped = False
        shutdown_complete = False

        with SimpleProgressBar(
            total=len(sources),
            desc='Processing B3 files',
            operation='processing',
        ) as progress_bar:
            executor, cancel_event, use_processes = self._create_executor(
                len(sources), worker_limit
            )
            state.effective_backend = 'process' if use_processes else 'thread'
            state.effective_worker_limit = worker_limit

            run = _SourceRun(
                sources=sources,
                target_tpmerc_codes=target_tpmerc_codes,
                staging_dir=staging_dir,
                executor=executor,
                cancel_event=cancel_event,
                use_processes=use_processes,
                worker_limit=worker_limit,
                source_descriptors=source_descriptors,
                all_markets=all_markets,
                schema_metadata=schema_metadata,
            )
            try:
                while active or next_index < len(sources):
                    if not admission_stopped:
                        (
                            next_index,
                            admission_stopped,
                        ) = await self._admit_sources(
                            run, active, next_index, state
                        )

                    if not active:
                        break

                    await asyncio.wait(
                        active, return_when=asyncio.FIRST_COMPLETED
                    )

                    if self._drain_completed_tasks(
                        active, state, progress_bar
                    ):
                        admission_stopped = True
            except BrokenProcessPool as error:
                logger.exception('B3 worker pool failed during submission')
                state.errors['executor'] = process_pool_failure_message(error)
            except (asyncio.CancelledError, ProcessingCancelledError):
                await self._shutdown_executor(
                    executor,
                    cancel_event,
                    cancel_futures=True,
                )
                shutdown_complete = True
                raise
            finally:
                if not shutdown_complete:
                    await self._shutdown_executor(
                        executor,
                        None,
                        cancel_futures=False,
                    )

        return state
