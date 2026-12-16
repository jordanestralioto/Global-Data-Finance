"""Repository state that binds semantic verification evidence.

The fingerprint hashes ``HEAD`` and the bytes of every changed path, minus
the derived evidence reports of every active change, so a report stops
being current the moment the repository changes.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

from harness import handoff_config


def evidence_exclusions() -> tuple[str, ...]:
    """Report files of every change, never only the one being verified.

    A gate report is derived output, not verified state. Excluding only the
    current change would let each sibling's report mutate the others'
    fingerprint, so no two changes could hold a green completion gate at once.
    """
    exclusions: list[str] = []
    if handoff_config.CHANGES_ROOT.is_dir():
        for change_dir in sorted(handoff_config.CHANGES_ROOT.iterdir()):
            if not change_dir.is_dir():
                continue
            prefix = f'openspec/changes/{change_dir.name}'
            exclusions.append(
                f'{prefix}/{handoff_config.SEMANTIC_EVIDENCE_PATH}'
            )
            exclusions.append(f'{prefix}/{handoff_config.EVIDENCE_PATH}')
    return tuple(exclusions)


def current_repository_fingerprint(
    *, exclude_paths: tuple[str, ...] = ()
) -> dict[str, object]:
    """Hash the current Git state and bytes of every changed repository path."""
    head_result = subprocess.run(
        ['git', 'rev-parse', 'HEAD'],
        cwd=handoff_config.REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if head_result.returncode != 0 or not head_result.stdout.strip():
        raise ValueError('unable to resolve Git HEAD for semantic evidence')
    status_command = [
        'git',
        'status',
        '--porcelain=v1',
        '--untracked-files=all',
        '-z',
    ]
    status_result = subprocess.run(
        status_command,
        cwd=handoff_config.REPO_ROOT,
        capture_output=True,
        check=False,
    )
    if status_result.returncode != 0:
        raise ValueError(
            'unable to resolve changed paths for semantic evidence'
        )
    excluded = {Path(item).as_posix() for item in exclude_paths}
    changed: set[str] = set()
    for raw_entry in status_result.stdout.split(b'\0'):
        if not raw_entry:
            continue
        entry = raw_entry.decode('utf-8', errors='surrogateescape')
        raw_path = entry[3:] if len(entry) >= 3 else entry
        if ' -> ' in raw_path:
            raw_path = raw_path.split(' -> ', 1)[1]
        normalized = Path(raw_path).as_posix()
        if normalized not in excluded:
            changed.add(normalized)

    files: list[dict[str, str]] = []
    for relative in sorted(changed):
        path = handoff_config.REPO_ROOT / relative
        if path.is_file():
            kind = 'file'
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
        elif path.is_symlink():
            kind = 'symlink'
            digest = hashlib.sha256(
                path.readlink().as_posix().encode()
            ).hexdigest()
        else:
            kind = 'missing'
            digest = ''
        files.append({'path': relative, 'kind': kind, 'sha256': digest})
    payload = {'head': head_result.stdout.strip(), 'files': files}
    encoded = json.dumps(
        payload, ensure_ascii=True, sort_keys=True, separators=(',', ':')
    ).encode('utf-8')
    return {
        'algorithm': 'sha256',
        'value': hashlib.sha256(encoded).hexdigest(),
        'head': payload['head'],
        'changedFiles': [item['path'] for item in files],
    }
