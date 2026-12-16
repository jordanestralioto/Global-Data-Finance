"""A staged CVM transfer reads its ZIP signature from a regular file only."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from globaldatafinance.brazil.cvm.ingestion import download_transfer

pytestmark = pytest.mark.unit


def test_signature_comes_from_the_staged_regular_file(tmp_path: Path) -> None:
    """The leading ZIP bytes are read from the staged file itself."""
    staged = tmp_path / 'archive.zip.part'
    staged.write_bytes(b'PK\x03\x04remaining bytes')

    assert download_transfer._read_signature(staged) == b'PK\x03\x04'


@pytest.mark.skipif(  # skip-reason: needs O_NOFOLLOW symlink refusal
    not hasattr(os, 'O_NOFOLLOW'), reason='O_NOFOLLOW is unavailable'
)
def test_signature_read_refuses_a_replacement_symlink(tmp_path: Path) -> None:
    """A swapped alias fails locally instead of reading another file."""
    other = tmp_path / 'other.zip'
    other.write_bytes(b'PK\x03\x04')
    staged = tmp_path / 'archive.zip.part'
    staged.symlink_to(other)

    with pytest.raises(OSError, match=r'archive\.zip\.part'):
        download_transfer._read_signature(staged)

    assert other.read_bytes() == b'PK\x03\x04'


@pytest.mark.skipif(  # skip-reason: needs POSIX named pipes
    not hasattr(os, 'mkfifo'), reason='Named pipes are unavailable'
)
def test_signature_read_refuses_a_special_file_without_waiting(
    tmp_path: Path,
) -> None:
    """A named pipe is refused at once instead of waiting for a writer."""
    staged = tmp_path / 'archive.zip.part'
    os.mkfifo(staged)

    with pytest.raises(OSError, match='not a regular file'):
        download_transfer._read_signature(staged)
