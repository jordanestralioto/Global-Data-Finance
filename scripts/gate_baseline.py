"""Shared AST-scope and JSON baseline helpers for quality-gate scripts."""

from __future__ import annotations

import ast
import json
import re
import sys
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

NUMBER_PATTERN = re.compile(r'\d+')
WHITESPACE_PATTERN = re.compile(r'\s+')
BASELINE_VERSION = 1


class GateBaselineError(RuntimeError):
    """Raised when a quality gate cannot execute or validate its baseline."""


@dataclass(frozen=True)
class ScopeSpan:
    """Source line span of one class or function definition."""

    start: int
    end: int
    qualified_name: str


def _collect_spans(
    body: Sequence[ast.stmt],
    prefix: tuple[str, ...] = (),
) -> list[ScopeSpan]:
    """Return nested class and function spans from an AST body."""
    spans: list[ScopeSpan] = []
    for node in body:
        if isinstance(
            node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        ):
            qual = (*prefix, node.name)
            end_line = node.end_lineno or node.lineno
            spans.append(ScopeSpan(node.lineno, end_line, '.'.join(qual)))
            spans.extend(_collect_spans(node.body, qual))
    return spans


def _parse_spans(file_path: Path) -> list[ScopeSpan]:
    """Parse one Python source file into scope spans."""
    try:
        source = file_path.read_text(encoding='utf-8')
        tree = ast.parse(source, filename=str(file_path))
    except (OSError, UnicodeDecodeError, SyntaxError) as err:
        raise GateBaselineError(f'cannot parse {file_path}: {err}') from err
    return _collect_spans(tree.body)


def enclosing_symbol_for_line(
    file_path: Path,
    row: int,
    cache: dict[Path, list[ScopeSpan]],
) -> str:
    """Return the innermost enclosing function or class name for ``row``."""
    resolved = file_path.resolve()
    if resolved not in cache:
        cache[resolved] = _parse_spans(resolved)
    matching = [
        span for span in cache[resolved] if span.start <= row <= span.end
    ]
    if not matching:
        return '<module>'
    innermost = min(
        matching, key=lambda span: (span.end - span.start, -span.start)
    )
    return innermost.qualified_name


def normalize_message(message: str) -> str:
    """Strip numeric values and collapse whitespace for stable identities."""
    stripped = NUMBER_PATTERN.sub('<N>', message)
    return WHITESPACE_PATTERN.sub(' ', stripped).strip()


def relative_posix(raw_path: str, root: Path) -> str:
    """Return a repository-relative POSIX path for one tool finding."""
    resolved_root = root.resolve()
    candidate = Path(raw_path)
    if not candidate.is_absolute():
        candidate = (resolved_root / candidate).resolve()
    else:
        candidate = candidate.resolve()
    try:
        return candidate.relative_to(resolved_root).as_posix()
    except ValueError:
        return candidate.as_posix()


def resolve_path(path: Path, root: Path) -> Path:
    """Resolve ``path`` relative to ``root`` when not already absolute."""
    return path if path.is_absolute() else root / path


def parse_baseline_entries(
    raw_text: str,
    source_label: str,
) -> list[object]:
    """Parse and validate the top-level schema of baseline JSON text."""
    try:
        payload = json.loads(raw_text)
    except json.JSONDecodeError as err:
        raise GateBaselineError(
            f'cannot parse baseline {source_label}: {err}'
        ) from err
    entries = payload.get('entries') if isinstance(payload, dict) else None
    if (
        not isinstance(payload, dict)
        or payload.get('version') != BASELINE_VERSION
        or not isinstance(entries, list)
    ):
        raise GateBaselineError(f'invalid baseline schema in {source_label}')
    return list(entries)


def read_baseline_entries(baseline_path: Path) -> list[object]:
    """Read and validate the top-level schema of a JSON baseline file."""
    try:
        raw_text = baseline_path.read_text(encoding='utf-8')
    except (OSError, UnicodeDecodeError) as err:
        raise GateBaselineError(
            f'cannot read baseline {baseline_path}: {err}'
        ) from err
    return parse_baseline_entries(raw_text, str(baseline_path))


def guard_counter_baseline_growth[IdentityT](
    current: Counter[IdentityT],
    existing: Counter[IdentityT],
    *,
    tag: str,
    render: Callable[[IdentityT], str],
) -> int:
    """Reject ``--write-baseline`` when an existing baseline would grow."""
    added, _ = compare_counters(current, existing, render=render)
    if not added:
        return 0
    sys.stderr.write(
        f'FAIL {tag}: --write-baseline refuses to grow an existing baseline:\n'
    )
    for identity, delta in added:
        sys.stderr.write(f'  + NEW ({delta}): {render(identity)}\n')
    sys.stderr.write(
        '\nResolution: fix every NEW finding in code; --write-baseline only '
        'prunes resolved entries from an existing baseline.\n'
    )
    return 1


def write_baseline_records(
    baseline_path: Path,
    entries: Sequence[dict[str, object]],
    *,
    tag: str,
    total_findings: int,
) -> int:
    """Write a deterministic baseline JSON file and report its summary."""
    payload = {'version': BASELINE_VERSION, 'entries': list(entries)}
    try:
        baseline_path.write_text(
            json.dumps(payload, indent=2) + '\n', encoding='utf-8'
        )
    except OSError as err:
        sys.stderr.write(f'ERROR {tag}: cannot write {baseline_path}: {err}\n')
        return 2
    sys.stdout.write(
        f'WROTE {tag}: {baseline_path} ({len(entries)} identities, '
        f'{total_findings} findings).\n'
    )
    return 0


def compare_counters[IdentityT](
    current: Counter[IdentityT],
    baseline: Counter[IdentityT],
    *,
    render: Callable[[IdentityT], str],
) -> tuple[list[tuple[IdentityT, int]], list[tuple[IdentityT, int]]]:
    """Return ``(added, stale)`` identity deltas vs the baseline."""
    added = [
        (identity, current[identity] - baseline.get(identity, 0))
        for identity in sorted(current, key=render)
        if current[identity] > baseline.get(identity, 0)
    ]
    stale = [
        (identity, baseline[identity] - current.get(identity, 0))
        for identity in sorted(baseline, key=render)
        if baseline[identity] > current.get(identity, 0)
    ]
    return added, stale


def report_counter_comparison[IdentityT](
    current: Counter[IdentityT],
    baseline: Counter[IdentityT],
    *,
    tag: str,
    title: str,
    render: Callable[[IdentityT], str],
    native_exit_code: int,
) -> int:
    """Emit PASS or FAIL diagnostics for counted finding identities."""
    added, stale = compare_counters(current, baseline, render=render)
    if not added and not stale:
        sys.stdout.write(
            f'PASS {tag}: 0 new findings ({sum(baseline.values())} baselined; '
            f'native_exit_code={native_exit_code}).\n'
        )
        return 0
    sys.stderr.write(
        f'FAIL {tag}: {title} (native_exit_code={native_exit_code}):\n'
    )
    for identity, delta in added:
        sys.stderr.write(f'  + NEW ({delta}): {render(identity)}\n')
    for identity, delta in stale:
        sys.stderr.write(f'  - STALE ({delta}): {render(identity)}\n')
    sys.stderr.write(
        '\nResolution: fix every NEW finding in code; for STALE entries, '
        'remove the resolved finding(s) from the baseline.\n'
    )
    return 1
