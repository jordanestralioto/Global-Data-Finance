"""Fail chosen reads or seeks of ZIP files the way a failing disk does."""

from __future__ import annotations

import io
import os
from collections.abc import Callable
from pathlib import Path
from typing import IO, Any, Literal

import pytest


class FailingZipReads:
    """Make reads or seeks of chosen files raise one ``OSError``.

    Only binary opens through :meth:`pathlib.Path.open` are affected. With
    ``below_offset``, only operations at a position before that offset fail,
    so the central directory stays readable while member bytes do not, or a
    seek to the end of the file still succeeds. With ``once``, only the first
    of those operations fails, as a transient disk error does.
    """

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        error: OSError,
        *,
        selects: Callable[[str], bool],
        below_offset: int | None = None,
        operation: Literal['read', 'seek'] = 'read',
        once: bool = False,
    ) -> None:
        """Route binary opens of the chosen paths to a failing reader."""
        self.error = error
        self.failed_offsets: list[int] = []
        failed_offsets = self.failed_offsets

        def fail_at(position: int) -> None:
            if once and failed_offsets:
                return
            if below_offset is None or position < below_offset:
                failed_offsets.append(position)
                raise error

        class _FailingReader(io.BufferedReader):
            def read(self, size: int | None = -1, /) -> bytes:
                if operation == 'read':
                    fail_at(self.tell())
                return super().read(size)

            def seek(self, target: int, whence: int = os.SEEK_SET, /) -> int:
                if operation == 'seek':
                    end = os.fstat(self.fileno()).st_size
                    fail_at(target + (0, self.tell(), end)[whence])
                return super().seek(target, whence)

        real_open: Callable[..., IO[Any]] = Path.open

        def open_path(
            path: Path, mode: str = 'r', *args: object, **kwargs: object
        ) -> IO[Any]:
            if mode == 'rb' and selects(str(path)):
                return _FailingReader(io.FileIO(path, 'r'))
            return real_open(path, mode, *args, **kwargs)

        monkeypatch.setattr(Path, 'open', open_path)
