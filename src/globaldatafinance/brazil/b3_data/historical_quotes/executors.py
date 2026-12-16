"""Create bounded B3 executors with caller-owned process initialization."""

from __future__ import annotations

import multiprocessing as mp
import os
import sys
from collections.abc import Callable
from concurrent.futures import (
    Executor,
    ProcessPoolExecutor,
    ThreadPoolExecutor,
)
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path
from threading import Event

from ....core import get_logger
from .async_execution import CancellationEvent, CancellationSignal
from .processing import ProcessingModeEnumB3

logger = get_logger(__name__)

SPAWN_ENTRYPOINT_GUIDANCE = (
    "Protect script execution with if __name__ == '__main__':, or set "
    'GDF_B3_EXECUTOR_BACKEND=thread before constructing HistoricalQuotesB3.'
)


def require_safe_spawn_entrypoint() -> None:
    """Reject extraction while CPython imports a spawned child's script."""
    if getattr(mp.current_process(), '_inheriting', False):
        raise RuntimeError(
            'B3 extraction cannot run during spawn bootstrap. '
            + SPAWN_ENTRYPOINT_GUIDANCE
        )


def process_pool_failure_message(error: BrokenProcessPool) -> str:
    """Preserve the pool error and offer conditional main-script guidance."""
    return (
        f'{error} If the calling script lacks a main guard: '
        + SPAWN_ENTRYPOINT_GUIDANCE
    )


def _spawn_incompatibility_reason() -> str | None:
    """Inspect caller metadata without importing or executing caller code."""
    if mp.current_process().daemon:
        return 'the calling process is a daemon'
    main = sys.modules.get('__main__')
    spec = getattr(main, '__spec__', None)
    name = getattr(spec, 'name', None)
    if (
        isinstance(name, str)
        and name not in {'', '__main__'}
        and getattr(spec, 'loader', None) is not None
    ):
        return None
    filename = getattr(main, '__file__', None)
    if filename and not str(filename).startswith('<'):
        try:
            path = Path(filename)
            if path.is_file() and os.access(path, os.R_OK):
                return None
        except OSError:
            pass
    return 'the main module has no importable spec or readable script file'


def can_use_b3_processes(
    source_count: int,
    worker_limit: int,
    *,
    processing_mode: ProcessingModeEnumB3,
    executor_backend: str,
) -> bool:
    """Apply the same resource and spawn eligibility policy to both phases."""
    if (
        executor_backend != 'process'
        or processing_mode is not ProcessingModeEnumB3.FAST
        or source_count < 2
        or worker_limit < 2
    ):
        return False
    if reason := _spawn_incompatibility_reason():
        logger.info('B3 process execution unavailable: %s', reason)
        return False
    return True


def create_b3_executor(
    source_count: int,
    worker_limit: int,
    *,
    processing_mode: ProcessingModeEnumB3,
    executor_backend: str,
    initializer: Callable[[CancellationSignal], None],
) -> tuple[Executor, CancellationEvent, bool]:
    """Share spawn selection while keeping phase-specific worker ownership."""
    use_processes = can_use_b3_processes(
        source_count,
        worker_limit,
        processing_mode=processing_mode,
        executor_backend=executor_backend,
    )
    if use_processes:
        context = mp.get_context('spawn')
        cancel_event = context.Event()
        return (
            ProcessPoolExecutor(
                max_workers=worker_limit,
                mp_context=context,
                initializer=initializer,
                initargs=(cancel_event,),
            ),
            cancel_event,
            True,
        )
    thread_limit = (
        1
        if processing_mode is ProcessingModeEnumB3.SLOW
        else max(1, min(source_count, worker_limit))
    )
    return ThreadPoolExecutor(max_workers=thread_limit), Event(), False
