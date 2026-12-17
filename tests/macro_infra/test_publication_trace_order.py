"""Campaign traces must not depend on the filesystem's directory order."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from multiprocessing import Pipe
from pathlib import Path

import pytest

from tests.support.publication_faults import FaultOperations

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(  # skip-reason: descriptors resolve through /proc
        sys.platform != 'linux',
        reason='traced cleanup resolves directory descriptors through /proc',
    ),
]


@pytest.mark.parametrize('reverse_listing', [False, True])
def test_traced_cleanup_removes_children_in_name_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reverse_listing: bool
) -> None:
    """Every shard records the same removals whatever order a disk lists."""
    destination = tmp_path / 'destination'
    stage = destination / 'stage'
    backups = stage / 'backups'
    backups.mkdir(parents=True)
    for name in ('0001-second.parquet', '0000-first.parquet'):
        (backups / name).write_bytes(b'backup')
    (stage / '.publication-journal.json').write_bytes(b'{}')
    status = stage.stat()
    if reverse_listing:
        native = os.scandir

        @contextmanager
        def reversed_listing(
            path: int | str = '.',
        ) -> Iterator[Iterator[os.DirEntry[str]]]:
            with native(path) as entries:
                yield iter(list(entries)[::-1])

        monkeypatch.setattr(os, 'scandir', reversed_listing)
    receiving, sending = Pipe(duplex=False)
    with receiving, sending:
        operations = FaultOperations(destination, sending)

        with operations.cleanup_primitives():
            operations.rmtree(
                stage, expected_identity=(status.st_dev, status.st_ino)
            )

        events = []
        while receiving.poll():
            events.append(json.loads(receiving.recv_bytes())['event'])
    removals = [
        (event['operation'], event['paths'])
        for event in events
        if event['edge'] == 'before'
    ]
    assert removals == [
        ('rmtree', ['stage']),
        ('cleanup.unlink', ['stage/.publication-journal.json']),
        ('cleanup.unlink', ['stage/backups/0000-first.parquet']),
        ('cleanup.unlink', ['stage/backups/0001-second.parquet']),
        ('cleanup.rmdir', ['stage/backups']),
        ('cleanup.rmdir', ['stage']),
    ]
    assert not stage.exists()
