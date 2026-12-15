"""Classification of tracked paths and evaluation against fixed limits."""

from __future__ import annotations

import stat
from fnmatch import fnmatchcase
from pathlib import Path

from harness.max_lines.model import (
    INVENTORY_PATH,
    BaselineEntry,
    ConfigError,
    Outcome,
    Policy,
    Record,
)
from harness.max_lines.registry import (
    ACTIONS,
    DATA_SKIPS,
    EXTENSIONLESS,
    HARD_SKIPS,
    INTERPRETERS,
    LIMITS,
    SUFFIXES,
)
from harness.max_lines.repository import tracked_paths


def count_lines(data: bytes) -> int:
    return data.count(b'\n') + (0 if not data or data.endswith(b'\n') else 1)


def shebang_interpreter(data: bytes) -> str | None:
    if not data.startswith(b'#!'):
        return None
    parts = (
        data.split(b'\n', 1)[0][2:].strip().decode('utf-8', 'replace').split()
    )
    if not parts:
        return None
    if parts[0].endswith('/env'):
        rest = parts[1:]
        if rest[:1] == ['-S']:
            rest = ' '.join(rest[1:]).split()
        return rest[0] if rest else None
    return parts[0].rsplit('/', 1)[-1]


def match_glob(pattern: str, path: str) -> bool:
    return _match_segments(pattern.split('/'), path.split('/'))


def _match_segments(patterns: list[str], parts: list[str]) -> bool:
    if not patterns:
        return not parts
    if patterns[0] == '**':
        return any(
            _match_segments(patterns[1:], parts[cut:])
            for cut in range(len(parts) + 1)
        )
    return (
        bool(parts)
        and fnmatchcase(parts[0], patterns[0])
        and _match_segments(patterns[1:], parts[1:])
    )


def hard_skip_reason(path: str) -> str | None:
    if path == INVENTORY_PATH:
        return 'generated-inventory'
    if path.startswith('docs/internal/sabatina/') and path.endswith('.md'):
        return 'sabatina-process-record'
    for prefix, reason in HARD_SKIPS:
        if path.startswith(prefix):
            return reason
    parts = path.split('/')
    if len(parts) >= 3 and parts[0] == 'skills' and parts[2] == 'references':
        return 'skill-reference'
    if 'evidence' in parts:
        return 'evidence'
    if 'snapshots' in parts:
        return 'snapshot'
    return None


def _is_source(path: str, data: bytes, policy: Policy) -> bool:
    """Recognize source by registry name, extension or supported shebang."""
    lower = path.lower()
    return (
        path.split('/')[-1] in EXTENSIONLESS
        or any(lower.endswith(ext) for ext in (*SUFFIXES, *policy[0]))
        or shebang_interpreter(data) in INTERPRETERS
    )


def classify(
    root: Path, path: str, policy: Policy
) -> tuple[str, str | None, bytes, bool]:
    try:
        info = (root / path).lstat()
    except OSError:
        return 'skip', 'missing-file', b'', False
    if stat.S_ISLNK(info.st_mode):
        return 'skip', 'symlink-not-dereferenced', b'', False
    if not stat.S_ISREG(info.st_mode):
        return 'skip', 'non-regular-file', b'', False
    try:
        data = (root / path).read_bytes()
    except OSError:
        return 'skip', 'missing-file', b'', False
    if b'\0' in data:
        return 'skip', 'binary-data', data, False
    hard = hard_skip_reason(path)
    if hard is not None and not (
        hard in DATA_SKIPS and _is_source(path, data, policy)
    ):
        return 'skip', hard, data, False
    matches = [(p, c, r) for p, c, r in policy[1] if match_glob(p, path)]
    if len(matches) > 1:
        names = ', '.join(pattern for pattern, _, _ in matches)
        raise ConfigError(f'ambiguous policy rules for {path}: {names}')
    if matches:
        _pattern, cls, reason = matches[0]
        return cls, reason, data, cls == 'skip'
    name = path.split('/')[-1]
    stem = name.rsplit('.', 1)[0] if '.' in name else name
    if (
        any(part in ('tests', 'test') for part in path.split('/'))
        or stem.startswith('test_')
        or stem.endswith('_test')
        or '.test.' in name
        or '.spec.' in name
    ):
        return 'test', None, data, False
    if (path.startswith('docs/') and path.endswith('.md')) or (
        name.startswith('README') and name.endswith('.md')
    ):
        return 'documentation', None, data, False
    if _is_source(path, data, policy):
        return 'production', None, data, False
    if shebang_interpreter(data) is not None or info.st_mode & 0o111:
        return 'unclassified', None, data, False
    return 'skip', 'unrecognized-non-executable', data, False


def evaluate(
    root: Path,
    policy: Policy,
    baseline: list[BaselineEntry],
    selectors: tuple[str, ...],
) -> Outcome:
    outcome = Outcome()
    paths = tracked_paths(root)
    selectors = _select(paths, selectors)
    entries = {entry.path: entry for entry in baseline}
    tracked = set(paths)
    for path in paths:
        cls, reason, data, policy_skip = classify(root, path, policy)
        if cls in ('skip', 'unclassified') and path in entries:
            outcome.violations.append(f'baseline entry not enforced: {path}')
        if cls == 'skip':
            record = Record(
                path, 'skip', None, None, reason, 'skip', policy_skip
            )
        elif cls == 'unclassified':
            outcome.errors.append(f'unclassified executable source: {path}')
            record = Record(
                path,
                'unclassified',
                count_lines(data),
                None,
                None,
                'unclassified',
            )
        else:
            count = count_lines(data)
            limit = LIMITS[cls]
            entry = entries.get(path)
            record = _enforced_record(path, cls, count, limit, entry, outcome)
            outcome.evaluated[path] = (cls, count)
        if not selectors or any(_matches(path, item) for item in selectors):
            outcome.records.append(record)
    for path in entries:
        if path not in tracked:
            outcome.violations.append(f'baseline entry not tracked: {path}')
    outcome.records.sort(key=lambda record: record.path)
    return outcome


def _enforced_record(
    path: str,
    cls: str,
    count: int,
    limit: int,
    entry: BaselineEntry | None,
    outcome: Outcome,
) -> Record:
    if entry is None:
        if count > limit:
            outcome.violations.append(
                f'{path} exceeds the {limit}-line {cls} limit'
            )
            return Record(path, cls, count, limit, None, 'violation')
        return Record(path, cls, count, limit, None, 'pass')
    if count <= limit:
        outcome.violations.append(f'stale baseline entry: {path}')
        return Record(path, cls, count, limit, None, 'violation')
    if (
        entry.classification != cls
        or entry.limit != limit
        or entry.action != ACTIONS[cls]
    ):
        outcome.violations.append(f'baseline entry class mismatch: {path}')
        return Record(path, cls, count, limit, None, 'violation')
    if count > entry.cap:
        outcome.violations.append(f'{path} exceeds baseline cap {entry.cap}')
        return Record(path, cls, count, limit, None, 'violation')
    return Record(path, cls, count, limit, None, 'baseline')


def _select(paths: list[str], selectors: tuple[str, ...]) -> tuple[str, ...]:
    normalized: list[str] = []
    for selector in selectors:
        parts = selector.split('/')
        while parts and parts[0] in ('', '.'):
            if parts[0] == '':
                raise ConfigError(f'invalid selector: {selector}')
            parts.pop(0)
        if '\\' in selector or '..' in parts or '' in parts:
            raise ConfigError(f'invalid selector: {selector}')
        clean = '/'.join(parts)
        if not any(_matches(path, clean) for path in paths):
            raise ConfigError(f'selector matches no tracked path: {selector}')
        normalized.append(clean)
    return tuple(normalized)


def _matches(path: str, selector: str) -> bool:
    return not selector or path == selector or path.startswith(selector + '/')
