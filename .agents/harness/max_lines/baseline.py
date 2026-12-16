"""Ratchet rules of the non-growing baseline.

The predecessor is the ``HEAD`` baseline when the working tree changes it,
otherwise the baseline of the first parent. Records may only shrink or
expire; additions, raised caps and reintroduction fail, except the bounded
one-time conversion of the historical self-hosting skip of the scanner.
"""

from __future__ import annotations

import json
from pathlib import Path

from harness.max_lines.classification import match_glob
from harness.max_lines.model import (
    BASELINE_NAME,
    LEGACY_SELF_HOSTING_RULE,
    POLICY_NAME,
    SCANNER_PATH,
    BaselineEntry,
    ConfigError,
    Policy,
)
from harness.max_lines.policy import parse_baseline, parse_policy_bytes
from harness.max_lines.registry import ACTIONS, LIMITS
from harness.max_lines.repository import (
    blob_at,
    commit_at,
    first_parent,
    history_commits,
)


def validate_baseline(
    root: Path,
    current_bytes: bytes | None,
    policy: Policy,
    evaluated: dict[str, tuple[str, int]],
) -> list[str]:
    worktree = parse_baseline(current_bytes) if current_bytes else []
    current = current_bytes or b''
    parent = first_parent(root, 'HEAD')
    predecessor = blob_at(root, 'HEAD', BASELINE_NAME)
    predecessor_rev = 'HEAD'
    if current == predecessor:
        predecessor_rev = parent or 'HEAD'
        predecessor = (
            blob_at(root, predecessor_rev, BASELINE_NAME, required=True)
            if parent is not None
            else None
        )
    if not current:
        if not predecessor:
            return []
        return [
            f'baseline removal invalid: {entry.path}'
            for entry in parse_baseline(predecessor)
            if evaluated.get(entry.path, (None, 0))[1] > entry.limit
        ]
    if predecessor:
        return _transition_check(
            root,
            worktree,
            parse_baseline(predecessor),
            policy,
            evaluated,
            predecessor_rev,
        )
    if parent is None:
        earlier = []
    else:
        commit_at(root, parent, required=True)
        earlier = history_commits(root, parent)
    if earlier:
        return ['baseline reintroduced after historical removal']
    return _bootstrap_check(worktree, evaluated)


def _transition_check(
    root: Path,
    worktree: list[BaselineEntry],
    predecessor: list[BaselineEntry],
    policy: Policy,
    evaluated: dict[str, tuple[str, int]],
    predecessor_rev: str,
) -> list[str]:
    violations: list[str] = []
    older = {entry.path: entry for entry in predecessor}
    added = [entry for entry in worktree if entry.path not in older]
    scanner_conversion = _is_self_hosting_conversion(
        root, added, policy, evaluated, predecessor_rev
    )
    for entry in worktree:
        previous = older.get(entry.path)
        if previous is None:
            if not (scanner_conversion and entry.path == SCANNER_PATH):
                violations.append(f'baseline added entry: {entry.path}')
        elif (entry.classification, entry.limit, entry.action) != (
            previous.classification,
            previous.limit,
            previous.action,
        ):
            violations.append(f'baseline changed entry: {entry.path}')
        elif entry.cap > previous.cap:
            violations.append(f'baseline raised cap: {entry.path}')
        elif (
            entry.cap < previous.cap
            and evaluated.get(entry.path, (None, 0))[1] > entry.cap
        ):
            violations.append(f'baseline cap no longer covers: {entry.path}')
    current = {entry.path for entry in worktree}
    violations.extend(
        f'baseline removal invalid: {entry.path}'
        for entry in predecessor
        if entry.path not in current
        and evaluated.get(entry.path, (None, 0))[1] > entry.limit
    )
    return violations


def _is_self_hosting_conversion(
    root: Path,
    added: list[BaselineEntry],
    policy: Policy,
    evaluated: dict[str, tuple[str, int]],
    predecessor_rev: str,
) -> bool:
    if len(added) != 1 or added[0].path != SCANNER_PATH:
        return False
    cls, count = evaluated.get(SCANNER_PATH, ('', 0))
    entry = added[0]
    if (
        cls != 'production'
        or count <= LIMITS[cls]
        or LEGACY_SELF_HOSTING_RULE in policy[1]
        or (
            entry.classification,
            entry.limit,
            entry.cap,
            entry.action,
        )
        != ('production', LIMITS['production'], count, ACTIONS['production'])
    ):
        return False
    historical = blob_at(root, predecessor_rev, POLICY_NAME)
    if historical is None:
        return False
    try:
        rules = parse_policy_bytes(historical)[1]
    except ConfigError:
        return False
    matching = [rule for rule in rules if match_glob(rule[0], SCANNER_PATH)]
    return matching == [LEGACY_SELF_HOSTING_RULE]


def _bootstrap_check(
    entries: list[BaselineEntry], evaluated: dict[str, tuple[str, int]]
) -> list[str]:
    violations: list[str] = []
    entry_paths = {entry.path for entry in entries}
    for entry in entries:
        item = evaluated.get(entry.path)
        if item is None or item[1] <= entry.limit:
            violations.append(f'baseline entry not over limit: {entry.path}')
        elif item[1] != entry.cap:
            violations.append(f'baseline cap mismatch: {entry.path}')
    violations.extend(
        f'missing baseline entry: {path}'
        for path, (cls, count) in evaluated.items()
        if count > LIMITS[cls] and path not in entry_paths
    )
    return violations


def bootstrap_payload(evaluated: dict[str, tuple[str, int]]) -> bytes:
    """Serialize the exact first baseline: every over-limit path at its count."""
    bootstrap_entries = [
        {
            'path': path,
            'classification': cls,
            'limit': LIMITS[cls],
            'cap': count,
            'action': ACTIONS[cls],
        }
        for path, (cls, count) in evaluated.items()
        if count > LIMITS[cls]
    ]
    bootstrap_entries.sort(key=lambda entry: str(entry['path']))
    payload = (
        json.dumps(
            {'version': 1, 'entries': bootstrap_entries},
            indent=2,
            ensure_ascii=False,
        )
        + '\n'
    )
    return payload.encode('utf-8')
