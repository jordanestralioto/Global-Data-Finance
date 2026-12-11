"""Block removal of chosen unpublished artifacts in owned tests."""

from __future__ import annotations

import errno
import logging
from pathlib import Path
from typing import Any

import pytest


class BlockedUnlink:
    """Fail removal of chosen paths the way a locked or read-only file does."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *paths: Path) -> None:
        """Patch ``Path.unlink`` so only the chosen paths fail to unlink."""
        self.failure = PermissionError(errno.EACCES, 'injected unlink failure')
        self.attempts: list[Path] = []
        blocked = frozenset(paths)
        original_unlink = Path.unlink

        def unlink(path: Path, *args: Any, **kwargs: Any) -> None:
            if path in blocked:
                self.attempts.append(path)
                raise self.failure
            original_unlink(path, *args, **kwargs)

        monkeypatch.setattr(Path, 'unlink', unlink)

    @staticmethod
    def cleanup_warnings(
        records: list[logging.LogRecord], path: Path
    ) -> list[tuple[int, BaseException | None]]:
        """Return the level and cause of each B3 cleanup diagnostic."""
        message = f'B3 Parquet temporary cleanup failed: {path}'
        return [
            (record.levelno, record.exc_info[1] if record.exc_info else None)
            for record in records
            if record.getMessage() == message
        ]
