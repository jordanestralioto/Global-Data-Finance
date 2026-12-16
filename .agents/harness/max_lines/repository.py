"""Git history and policy-artifact I/O inside the repository boundary.

Tracked paths come from ``git ls-files -z``; historical baselines and
policies come from exact commits. Artifacts are read and written without
following a symbolic link in any path component, so an external file can
never be read or overwritten through the repository.
"""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

from harness.max_lines.model import BASELINE_NAME, ConfigError


def git(root: Path, args: list[str]) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ['git', '-C', str(root), *args], capture_output=True, check=False
    )


def repo_root() -> Path:
    proc = git(Path.cwd(), ['rev-parse', '--show-toplevel'])
    if proc.returncode != 0:
        raise ConfigError('tracked-file discovery requires a Git repository')
    return Path(proc.stdout.decode('utf-8', 'replace').strip())


def tracked_paths(root: Path) -> list[str]:
    proc = git(root, ['ls-files', '-z'])
    if proc.returncode != 0:
        raise ConfigError('tracked-file discovery failed')
    return sorted(
        p.decode('utf-8', 'replace') for p in proc.stdout.split(b'\0') if p
    )


def commit_at(root: Path, rev: str, *, required: bool = False) -> str | None:
    proc = git(root, ['rev-parse', '--verify', rev + '^{commit}'])
    if proc.returncode:
        if required:
            raise ConfigError(
                f'cannot read required baseline predecessor {rev}'
            )
        return None
    return proc.stdout.decode('ascii', 'replace').strip()


def blob_at(
    root: Path, rev: str, path: str, *, required: bool = False
) -> bytes | None:
    commit = commit_at(root, rev, required=required)
    if commit is None:
        return None
    listing = git(root, ['ls-tree', '-z', commit, '--', path])
    if listing.returncode:
        raise ConfigError(f'cannot read Git revision {rev}')
    for entry in listing.stdout.split(b'\0'):
        name = (
            entry.rsplit(b'\t', 1)[-1].decode('utf-8', 'replace')
            if entry
            else ''
        )
        if name == path:
            shown = git(root, ['show', commit + ':' + path])
            if shown.returncode:
                raise ConfigError(f'cannot read baseline at revision {rev}')
            return shown.stdout
    return None


def first_parent(root: Path, rev: str) -> str | None:
    commit = commit_at(root, rev)
    if commit is None:
        return None
    proc = git(root, ['cat-file', '-p', commit])
    if proc.returncode:
        raise ConfigError(f'cannot read Git revision {rev}')
    for line in proc.stdout.splitlines():
        if line.startswith(b'parent '):
            return line[7:].decode('ascii', 'replace')
    return None


def history_commits(root: Path, rev: str | None) -> list[str]:
    args = ['log', '--format=%H', *([rev] if rev else []), '--', BASELINE_NAME]
    proc = git(root, args)
    if proc.returncode:
        raise ConfigError('cannot read Git history for the baseline')
    return proc.stdout.decode('utf-8', 'replace').split()


def _artifact_path(root: Path, relative: str) -> Path:
    target = root
    parts = Path(relative).parts
    for index, part in enumerate(parts):
        target /= part
        try:
            info = target.lstat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise ConfigError(
                f'cannot inspect artifact {relative}: {exc}'
            ) from exc
        if stat.S_ISLNK(info.st_mode):
            raise ConfigError(f'artifact path is a symbolic link: {relative}')
        if index < len(parts) - 1 and not stat.S_ISDIR(info.st_mode):
            raise ConfigError(
                f'artifact directory is not a directory: {relative}'
            )
        if index == len(parts) - 1 and not stat.S_ISREG(info.st_mode):
            raise ConfigError(f'artifact is not a regular file: {relative}')
    return target


def read_artifact(root: Path, relative: str) -> bytes | None:
    path = _artifact_path(root, relative)
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
    try:
        with os.fdopen(os.open(path, flags), 'rb') as artifact:
            return artifact.read()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ConfigError(f'cannot read artifact {relative}: {exc}') from exc


def write_artifact(root: Path, relative: str, data: bytes) -> None:
    path = _artifact_path(root, relative)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ConfigError(
            f'cannot create artifact directory {relative}: {exc}'
        ) from exc
    path = _artifact_path(root, relative)
    flags = (
        os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, 'O_NOFOLLOW', 0)
    )
    try:
        with os.fdopen(os.open(path, flags, 0o666), 'wb') as artifact:
            artifact.write(data)
    except OSError as exc:
        raise ConfigError(f'cannot write artifact {relative}: {exc}') from exc
