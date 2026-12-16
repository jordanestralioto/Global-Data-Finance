#!/usr/bin/env python3
"""Enforce cognitive complexity limits with an identity-and-cap baseline.

Runs read-only ``complexipy`` with ``--isolated`` and ``--no-ignore`` across
``src``, ``tests``, ``scripts``, and ``examples``. Each finding over the
configured threshold is identified by repository-relative path and qualified
function name, independent of line numbers.

Any new function above the limit, any complexity increase above a baselined
entry's cap, or any stale baseline entry whose function dropped within the
limit fails with exit 1. Parse, execution, or schema errors fail closed with
exit 2.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

if __package__ in {None, ''}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.gate_baseline import (
    GateBaselineError,
    parse_baseline_entries,
    read_baseline_entries,
    relative_posix,
    resolve_path,
    write_baseline_records,
)
from scripts.process_runner import ProcessRunnerError, run_process

TAG = '[COMPLEXIPY]'
DEFAULT_BASELINE = '.complexipy-baseline.json'
DEFAULT_MAX_COMPLEXITY = 15
DEFAULT_PATHS: tuple[str, ...] = ('src', 'tests', 'scripts', 'examples')


@dataclass(frozen=True, order=True)
class ComplexityIdentity:
    """Stable identity of one function exceeding cognitive complexity."""

    path: str
    function: str

    def render(self) -> str:
        """Render a concise diagnostic label."""
        return f'{self.path}::{self.function}'


@dataclass(frozen=True)
class ComplexityRecord:
    """Observed or baselined occurrence count and complexity ceiling."""

    count: int
    max_complexity: int

    def to_entry(self, identity: ComplexityIdentity) -> dict[str, object]:
        """Serialize one identity record for baseline storage."""
        return {
            'path': identity.path,
            'function': identity.function,
            'count': self.count,
            'max_complexity': self.max_complexity,
        }


type RecordMap = dict[ComplexityIdentity, ComplexityRecord]
type RecordDelta = tuple[ComplexityIdentity, int, int]


BASE_CMD = ('uv', 'run', '--locked', '--no-sync', 'complexipy')
FIXED_FLAGS = ('--isolated', '--no-ignore', '--output-format', 'json')


def build_command(
    paths: Sequence[str],
    max_complexity: int,
    *,
    output_path: str = '<output>',
    cache_dir: str = '<cache_dir>',
) -> list[str]:
    """Return the canonical read-only complexipy invocation."""
    return [
        *BASE_CMD,
        *FIXED_FLAGS,
        '--max-complexity-allowed',
        str(max_complexity),
        '--output',
        output_path,
        '--cache-dir',
        cache_dir,
        '--color',
        'no',
        *paths,
    ]


def _run_complexipy_json(
    root: Path, paths: Sequence[str], max_complexity: int
) -> tuple[list[dict[str, object]], int]:
    """Run complexipy into a temporary JSON file and return parsed items."""
    with tempfile.TemporaryDirectory(prefix='gdf-complexipy-') as tmp_dir:
        report_path = Path(tmp_dir) / 'report.json'
        command = build_command(
            paths,
            max_complexity,
            output_path=str(report_path),
            cache_dir=str(Path(tmp_dir) / 'cache'),
        )
        try:
            result = run_process(
                command, cwd=root, check=False, encoding_errors='replace'
            )
        except ProcessRunnerError as err:
            raise GateBaselineError(f'cannot run complexipy: {err}') from err
        detail = result.stderr.strip() or result.stdout.strip()
        if result.returncode not in {0, 1}:
            raise GateBaselineError(
                f'complexipy exited {result.returncode}: {detail}'
            )
        if (
            result.stderr.strip()
            or 'error: Failed to process' in result.stdout
        ):
            raise GateBaselineError(
                f'complexipy failed to process input: {detail}'
            )
        try:
            payload = json.loads(report_path.read_text(encoding='utf-8'))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as err:
            raise GateBaselineError(
                f'cannot read complexipy JSON report: {err}'
            ) from err
    if not isinstance(payload, list):
        raise GateBaselineError('complexipy JSON report must be a list')
    items = [item for item in payload if isinstance(item, dict)]
    return items, result.returncode


def _extract_over_limit(
    items: Sequence[dict[str, object]], root: Path, max_complexity: int
) -> RecordMap:
    """Filter complexipy JSON items exceeding ``max_complexity``."""
    records: RecordMap = {}
    for item in items:
        raw_path, function, complexity = (
            item.get('path'),
            item.get('function_name'),
            item.get('complexity'),
        )
        if (
            not isinstance(raw_path, str)
            or not isinstance(function, str)
            or type(complexity) is not int
        ):
            raise GateBaselineError(f'incomplete complexipy item: {item!r}')
        if complexity <= max_complexity:
            continue
        identity = ComplexityIdentity(
            path=relative_posix(raw_path, root), function=function
        )
        previous = records.get(identity)
        records[identity] = (
            ComplexityRecord(1, complexity)
            if previous is None
            else ComplexityRecord(
                previous.count + 1, max(previous.max_complexity, complexity)
            )
        )
    return records


def collect_findings(
    root: Path, paths: Sequence[str], max_complexity: int
) -> tuple[RecordMap, int]:
    """Run complexipy and return over-limit findings plus native exit code."""
    items, native_rc = _run_complexipy_json(root, paths, max_complexity)
    findings = _extract_over_limit(items, root, max_complexity)
    if native_rc == 1 and not findings:
        raise GateBaselineError(
            'complexipy exited 1 with no functions over threshold'
        )
    if native_rc == 0 and findings:
        raise GateBaselineError(
            'complexipy exited 0 despite functions over threshold'
        )
    return findings, native_rc


def _parse_entry(entry: object) -> tuple[ComplexityIdentity, ComplexityRecord]:
    """Validate and parse one serialized complexipy baseline entry."""
    if not isinstance(entry, dict):
        raise GateBaselineError('baseline entry must be an object')
    path, fn = entry.get('path'), entry.get('function')
    count, cap = entry.get('count'), entry.get('max_complexity')
    if (
        not isinstance(path, str)
        or not isinstance(fn, str)
        or type(count) is not int
        or count <= 0
        or type(cap) is not int
        or cap <= 0
    ):
        raise GateBaselineError(f'invalid baseline entry: {entry!r}')
    return ComplexityIdentity(path, fn), ComplexityRecord(count, cap)


def _build_records(entries: Sequence[object]) -> RecordMap:
    """Validate and index parsed baseline entry objects."""
    records: RecordMap = {}
    for entry in entries:
        identity, record = _parse_entry(entry)
        if identity in records:
            raise GateBaselineError(
                f'duplicate baseline identity: {identity.render()}'
            )
        records[identity] = record
    return records


def parse_baseline_text(raw_text: str, source_label: str) -> RecordMap:
    """Parse and validate complexipy baseline JSON text."""
    return _build_records(parse_baseline_entries(raw_text, source_label))


def load_baseline(baseline_path: Path) -> RecordMap:
    """Load and validate the committed complexipy identity baseline."""
    return _build_records(read_baseline_entries(baseline_path))


def compare_records(
    current: RecordMap, baseline: RecordMap
) -> tuple[
    list[RecordDelta], list[RecordDelta], list[tuple[ComplexityIdentity, int]]
]:
    """Return ``(added, regressed, stale)`` comparisons against baseline."""
    added: list[RecordDelta] = []
    regressed: list[RecordDelta] = []
    stale: list[tuple[ComplexityIdentity, int]] = []
    for identity in sorted(current):
        cur, base = current[identity], baseline.get(identity)
        if base is None:
            added.append((identity, cur.count, cur.max_complexity))
            continue
        if cur.count > base.count:
            added.append(
                (identity, cur.count - base.count, cur.max_complexity)
            )
        if cur.max_complexity > base.max_complexity:
            regressed.append(
                (identity, base.max_complexity, cur.max_complexity)
            )
    for identity in sorted(baseline):
        base = baseline[identity]
        cur_count = current[identity].count if identity in current else 0
        if base.count > cur_count:
            stale.append((identity, base.count - cur_count))
    return added, regressed, stale


def _emit_growth(
    added: Sequence[RecordDelta],
    regressed: Sequence[RecordDelta],
    max_complexity: int,
) -> None:
    """Write ``NEW`` and ``GREW`` complexity lines to stderr."""
    for identity, delta, score in added:
        sys.stderr.write(
            f'  + NEW ({delta}): {identity.render()} '
            f'(complexity={score} > {max_complexity})\n'
        )
    for identity, old_cap, new_score in regressed:
        sys.stderr.write(
            f'  + GREW: {identity.render()} '
            f'(complexity={new_score} > baselined {old_cap})\n'
        )


def report_comparison(
    current: RecordMap,
    baseline: RecordMap,
    *,
    max_complexity: int,
    native_exit_code: int,
) -> int:
    """Emit PASS or FAIL diagnostics for cognitive complexity findings."""
    added, regressed, stale = compare_records(current, baseline)
    if not added and not regressed and not stale:
        total = sum(record.count for record in baseline.values())
        sys.stdout.write(
            f'PASS {TAG}: 0 new findings (limit={max_complexity}, '
            f'{total} baselined; native_exit_code={native_exit_code}).\n'
        )
        return 0
    sys.stderr.write(
        f'FAIL {TAG}: cognitive complexity policy violations '
        f'(limit={max_complexity}, native_exit_code={native_exit_code}):\n'
    )
    _emit_growth(added, regressed, max_complexity)
    for identity, delta in stale:
        sys.stderr.write(f'  - STALE ({delta}): {identity.render()}\n')
    sys.stderr.write(
        '\nResolution: simplify every NEW or GREW routine to meet the '
        f'limit ({max_complexity}); remove STALE entries from the baseline.\n'
    )
    return 1


def build_parser() -> argparse.ArgumentParser:
    """Build CLI parser for the cognitive complexity gate."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--max-complexity', type=int, default=DEFAULT_MAX_COMPLEXITY
    )
    parser.add_argument(
        '--baseline', type=Path, default=Path(DEFAULT_BASELINE)
    )
    parser.add_argument('--paths', nargs='+', default=list(DEFAULT_PATHS))
    parser.add_argument('--write-baseline', action='store_true')
    return parser


def _guard_baseline_write(
    current: RecordMap, existing: RecordMap, *, max_complexity: int
) -> int:
    """Reject ``--write-baseline`` when an existing baseline would grow."""
    added, regressed, _ = compare_records(current, existing)
    if not added and not regressed:
        return 0
    sys.stderr.write(
        f'FAIL {TAG}: --write-baseline refuses to grow an existing baseline:\n'
    )
    _emit_growth(added, regressed, max_complexity)
    sys.stderr.write(
        '\nResolution: simplify every NEW or GREW routine in code; '
        '--write-baseline only prunes resolved entries.\n'
    )
    return 1


def main(argv: Sequence[str] | None = None) -> int:
    """Execute the cognitive complexity identity-baseline gate."""
    args = build_parser().parse_args(argv)
    if args.max_complexity <= 0:
        sys.stderr.write(
            f'ERROR {TAG}: --max-complexity must be a positive integer\n'
        )
        return 2
    root = Path.cwd()
    baseline_path = resolve_path(args.baseline, root)
    try:
        current, native_rc = collect_findings(
            root, args.paths, args.max_complexity
        )
        if args.write_baseline:
            if baseline_path.exists():
                existing = load_baseline(baseline_path)
                if _guard_baseline_write(
                    current, existing, max_complexity=args.max_complexity
                ):
                    return 1
            entries = [
                current[identity].to_entry(identity)
                for identity in sorted(current)
            ]
            total = sum(record.count for record in current.values())
            return write_baseline_records(
                baseline_path, entries, tag=TAG, total_findings=total
            )
        baseline = load_baseline(baseline_path)
    except GateBaselineError as err:
        sys.stderr.write(f'ERROR {TAG}: {err}\n')
        return 2
    return report_comparison(
        current,
        baseline,
        max_complexity=args.max_complexity,
        native_exit_code=native_rc,
    )


if __name__ == '__main__':
    raise SystemExit(main())
