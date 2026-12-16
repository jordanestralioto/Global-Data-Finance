"""Git object and revision helpers for the baseline ratchet gate."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Mapping
from pathlib import Path

from scripts.gate_baseline import GateBaselineError
from scripts.git_changes import GitInspectionError, run_git_command


def parse_gitleaks_text(raw_text: str, source_label: str) -> Counter[str]:
    """Parse and validate a Gitleaks JSON baseline into fingerprint counts."""
    try:
        payload = json.loads(raw_text)
    except json.JSONDecodeError as err:
        raise GateBaselineError(
            f'cannot parse baseline {source_label}: {err}'
        ) from err
    if not isinstance(payload, list):
        raise GateBaselineError(
            f'gitleaks baseline must be a JSON list in {source_label}'
        )
    counts: Counter[str] = Counter()
    for entry in payload:
        if not isinstance(entry, dict):
            raise GateBaselineError(
                f'gitleaks entry must be an object in {source_label}'
            )
        fingerprint = entry.get('Fingerprint')
        if not isinstance(fingerprint, str) or not fingerprint.strip():
            raise GateBaselineError(
                f'gitleaks entry missing Fingerprint in {source_label}'
            )
        counts[fingerprint] += 1
    return counts


def ensure_git_repo(root: Path) -> None:
    """Verify ``root`` is inside a readable Git work tree."""
    result = run_git_command(
        ['rev-parse', '--is-inside-work-tree'], root, check=False
    )
    if result.returncode != 0 or result.stdout.strip() != 'true':
        detail = result.stderr.strip() or 'not inside a Git repository'
        raise GitInspectionError(detail)


def resolve_optional_commit(root: Path, revision: str) -> str | None:
    """Return full commit SHA for ``revision``, or None when absent."""
    result = run_git_command(
        ['rev-parse', '--verify', '--quiet', f'{revision}^{{commit}}'],
        root,
        check=False,
    )
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def read_commit_blob(
    root: Path, revision: str | None, rel_path: str
) -> str | None:
    """Read UTF-8 text of ``rel_path`` at ``revision``, or None if absent."""
    if revision is None:
        return None
    obj = f'{revision}:{rel_path}'
    exists = run_git_command(['cat-file', '-e', obj], root, check=False)
    if exists.returncode != 0:
        return None
    return run_git_command(['show', obj], root).stdout


def read_index_blob(root: Path, rel_path: str) -> str | None:
    """Read UTF-8 text of ``rel_path`` from the Git index, or None."""
    staged = run_git_command(['ls-files', '--stage', '--', rel_path], root)
    if not staged.stdout.strip():
        return None
    return run_git_command(['show', f':{rel_path}'], root).stdout


def read_worktree(file_path: Path) -> str | None:
    """Read UTF-8 text from ``file_path`` when it exists on disk."""
    if not file_path.exists():
        return None
    try:
        return file_path.read_text(encoding='utf-8')
    except (OSError, UnicodeDecodeError) as err:
        raise GateBaselineError(f'cannot read {file_path}: {err}') from err


def existed_in_history(
    root: Path, revision: str | None, rel_path: str
) -> bool:
    """Return whether ``rel_path`` ever existed in ``revision``'s history."""
    if revision is None:
        return False
    result = run_git_command(
        ['log', '-n', '1', '--format=%H', revision, '--', rel_path], root
    )
    return bool(result.stdout.strip())


def first_creation_commit(
    root: Path, base_rev: str, target_rev: str, rel_path: str
) -> str | None:
    """Return the first commit in ``base_rev..target_rev`` adding a path."""
    result = run_git_command(
        [
            'log',
            '--reverse',
            '--diff-filter=A',
            '--format=%H',
            f'{base_rev}..{target_rev}',
            '--',
            rel_path,
        ],
        root,
    )
    lines = [
        line.strip() for line in result.stdout.splitlines() if line.strip()
    ]
    return lines[0] if lines else None


def detect_push_range(
    root: Path, environ: Mapping[str, str]
) -> tuple[str, str] | None:
    """Return ``(from_rev, to_rev)`` for an incremental pre-commit push."""
    from_raw = environ.get('PRE_COMMIT_FROM_REF', '').strip()
    to_raw = environ.get('PRE_COMMIT_TO_REF', '').strip()
    if not from_raw or not to_raw or set(from_raw) == {'0'}:
        return None
    from_rev = resolve_optional_commit(root, from_raw)
    to_rev = resolve_optional_commit(root, to_raw)
    if from_rev is None or to_rev is None:
        return None
    return from_rev, to_rev
