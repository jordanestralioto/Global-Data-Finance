#!/usr/bin/env python3
"""Enforce strict Ruff structural and convention rules with identity baseline.

Runs read-only Ruff checks using ``.ruff-strict.toml`` with ``--ignore-noqa``
across ``src``, ``tests``, ``scripts``, and ``examples`` plus ``PT``/``B011``
on ``tests``. Each finding is identified by repository-relative path, rule
code, qualified name of the innermost enclosing function or class (or
``<module>``), and message with numeric literals removed.

Any identity occurring more often than recorded in
``.ruff-strict-baseline.json`` fails (exit 1), even when another historical
finding disappears. Stale baseline entries whose count dropped also fail
(exit 1) so historical debt only shrinks. Infrastructure or baseline schema
errors fail closed with exit 2.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

if __package__ in {None, ''}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.gate_baseline import (
    GateBaselineError,
    ScopeSpan,
    compare_counters,
    enclosing_symbol_for_line,
    guard_counter_baseline_growth,
    normalize_message,
    parse_baseline_entries,
    read_baseline_entries,
    relative_posix,
    resolve_path,
    write_baseline_records,
)
from scripts.process_runner import ProcessRunnerError, run_process

TAG = '[RUFF_STRICT]'
DEFAULT_CONFIG = '.ruff-strict.toml'
DEFAULT_BASELINE = '.ruff-strict-baseline.json'
ALL_PATHS: tuple[str, ...] = ('src', 'tests', 'scripts', 'examples')
TEST_PATHS: tuple[str, ...] = ('tests',)
TEST_SELECT_RULES = 'PT,B011'


class StrictLintError(GateBaselineError):
    """Raised when Ruff execution or baseline handling fails."""


@dataclass(frozen=True, order=True)
class FindingIdentity:
    """Stable finding identity independent of line numbers and counts."""

    path: str
    code: str
    symbol: str
    message: str

    def to_record(self, count: int) -> dict[str, object]:
        """Serialize one identity with its expected count."""
        return {
            'path': self.path,
            'code': self.code,
            'symbol': self.symbol,
            'message': self.message,
            'count': count,
        }

    def render(self) -> str:
        """Render a concise diagnostic label."""
        return f'{self.path}::{self.symbol} [{self.code}] {self.message}'


def build_scan_commands(
    config_path: str | Path,
    *,
    all_paths: Sequence[str] = ALL_PATHS,
    test_paths: Sequence[str] = TEST_PATHS,
    test_rules: str = TEST_SELECT_RULES,
) -> tuple[tuple[str, ...], ...]:
    """Return the canonical read-only Ruff JSON commands for this gate."""
    config_arg = (
        config_path.as_posix()
        if isinstance(config_path, Path)
        else str(config_path)
    )
    base_cmd = (
        'uv',
        'run',
        '--locked',
        '--no-sync',
        'ruff',
        'check',
        '--config',
        config_arg,
        '--ignore-noqa',
        '--output-format',
        'json',
        '--exit-zero',
    )
    return (
        (*base_cmd, *all_paths),
        (*base_cmd, '--select', test_rules, *test_paths),
    )


def _run_ruff_json(
    command: Sequence[str], root: Path
) -> list[dict[str, object]]:
    """Run one read-only Ruff JSON command and parse its finding list."""
    try:
        result = run_process(
            list(command),
            cwd=root,
            check=False,
            encoding_errors='replace',
        )
    except ProcessRunnerError as err:
        raise StrictLintError(f'cannot run ruff: {err}') from err
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip()
        raise StrictLintError(f'ruff exited {result.returncode}: {detail}')
    raw = result.stdout.strip()
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as err:
        raise StrictLintError(f'invalid ruff JSON output: {err}') from err
    if not isinstance(parsed, list):
        raise StrictLintError('ruff JSON output must be a list')
    return [item for item in parsed if isinstance(item, dict)]


def _extract_finding(
    item: dict[str, object],
    root: Path,
    span_cache: dict[Path, list[ScopeSpan]],
) -> FindingIdentity:
    """Convert one Ruff JSON finding object into a stable identity."""
    filename = item.get('filename')
    code = item.get('code')
    message = item.get('message')
    location = item.get('location')
    if (
        not isinstance(filename, str)
        or not isinstance(code, str)
        or not isinstance(message, str)
        or not isinstance(location, dict)
    ):
        raise StrictLintError('incomplete ruff finding object')
    row = location.get('row')
    if not isinstance(row, int):
        raise StrictLintError('ruff finding missing integer row')
    rel_path = relative_posix(filename, root)
    symbol = enclosing_symbol_for_line(root / rel_path, row, span_cache)
    return FindingIdentity(
        path=rel_path,
        code=code,
        symbol=symbol,
        message=normalize_message(message),
    )


def collect_findings(
    root: Path, config_path: Path
) -> Counter[FindingIdentity]:
    """Run strict structural/convention and test-style Ruff scans."""
    if not config_path.is_file():
        raise StrictLintError(f'missing Ruff strict config: {config_path}')
    span_cache: dict[Path, list[ScopeSpan]] = {}
    counts: Counter[FindingIdentity] = Counter()
    for command in build_scan_commands(config_path):
        for item in _run_ruff_json(command, root):
            counts[_extract_finding(item, root, span_cache)] += 1
    return counts


def _parse_entry(entry: object) -> tuple[FindingIdentity, int]:
    """Validate and parse one serialized baseline entry."""
    if not isinstance(entry, dict):
        raise StrictLintError('baseline entry must be an object')
    path = entry.get('path')
    code = entry.get('code')
    symbol = entry.get('symbol')
    message = entry.get('message')
    count = entry.get('count')
    if (
        not isinstance(path, str)
        or not isinstance(code, str)
        or not isinstance(symbol, str)
        or not isinstance(message, str)
        or type(count) is not int
        or count <= 0
    ):
        raise StrictLintError(f'invalid baseline entry: {entry!r}')
    return FindingIdentity(path, code, symbol, message), count


def _build_counts(entries: Sequence[object]) -> Counter[FindingIdentity]:
    """Validate and index parsed Ruff strict baseline entries."""
    counts: Counter[FindingIdentity] = Counter()
    for entry in entries:
        identity, count = _parse_entry(entry)
        if identity in counts:
            raise StrictLintError(
                f'duplicate baseline identity: {identity.render()}'
            )
        counts[identity] = count
    return counts


def parse_baseline_text(
    raw_text: str,
    source_label: str,
) -> Counter[FindingIdentity]:
    """Parse and validate strict Ruff baseline JSON text."""
    return _build_counts(parse_baseline_entries(raw_text, source_label))


def load_baseline(baseline_path: Path) -> Counter[FindingIdentity]:
    """Load and validate the committed identity baseline JSON."""
    return _build_counts(read_baseline_entries(baseline_path))


def _report_comparison(
    current: Counter[FindingIdentity],
    baseline: Counter[FindingIdentity],
) -> int:
    """Emit PASS or FAIL diagnostics for current findings vs baseline."""
    added, stale = compare_counters(
        current, baseline, render=lambda item: item.render()
    )
    if not added and not stale:
        sys.stdout.write(
            f'PASS {TAG}: 0 new findings '
            f'({sum(baseline.values())} baselined).\n'
        )
        return 0
    sys.stderr.write(f'FAIL {TAG}: strict Ruff policy violations:\n')
    for identity, delta in added:
        sys.stderr.write(f'  + NEW ({delta}): {identity.render()}\n')
    for identity, delta in stale:
        sys.stderr.write(f'  - STALE ({delta}): {identity.render()}\n')
    sys.stderr.write(
        '\nResolution: fix every NEW finding in code; for STALE entries, '
        'remove the resolved finding(s) from the baseline.\n'
    )
    return 1


def build_parser() -> argparse.ArgumentParser:
    """Build CLI parser for strict Ruff gate."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--config',
        type=Path,
        default=Path(DEFAULT_CONFIG),
        help=f'Ruff strict TOML config (default: {DEFAULT_CONFIG}).',
    )
    parser.add_argument(
        '--baseline',
        type=Path,
        default=Path(DEFAULT_BASELINE),
        help=f'Identity baseline JSON path (default: {DEFAULT_BASELINE}).',
    )
    parser.add_argument(
        '--write-baseline',
        action='store_true',
        help='Write current findings to baseline during adoption or cleanup.',
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Execute the strict Ruff identity-baseline gate."""
    args = build_parser().parse_args(argv)
    root = Path.cwd()
    config_path = resolve_path(args.config, root)
    baseline_path = resolve_path(args.baseline, root)
    try:
        current = collect_findings(root, config_path)
        if args.write_baseline:
            if baseline_path.exists():
                existing = load_baseline(baseline_path)
                if guard_counter_baseline_growth(
                    current,
                    existing,
                    tag=TAG,
                    render=lambda identity: identity.render(),
                ):
                    return 1
            entries = [
                identity.to_record(current[identity])
                for identity in sorted(current)
            ]
            return write_baseline_records(
                baseline_path,
                entries,
                tag=TAG,
                total_findings=sum(current.values()),
            )
        baseline = load_baseline(baseline_path)
    except GateBaselineError as err:
        sys.stderr.write(f'ERROR {TAG}: {err}\n')
        return 2
    return _report_comparison(current, baseline)


if __name__ == '__main__':
    raise SystemExit(main())
