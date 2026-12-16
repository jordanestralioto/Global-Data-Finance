#!/usr/bin/env python3
"""Enforce Vulture unused-definition and unreachable-code checks with baseline.

Runs read-only ``vulture`` across ``src``, ``scripts``, and ``examples`` with
explicit native exit-code mapping (0 = clean, 3 = findings, 1/2/other = error).
Each finding is identified by repository-relative path, innermost enclosing AST
symbol, and diagnostic message, independent of line numbers.

Any identity occurring more often than recorded in ``.vulture-baseline.json``
fails (exit 1). Stale baseline entries also fail (exit 1) so historical debt
only shrinks. Execution, syntax, or schema errors fail closed with exit 2.
"""

from __future__ import annotations

import argparse
import re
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
    enclosing_symbol_for_line,
    guard_counter_baseline_growth,
    parse_baseline_entries,
    read_baseline_entries,
    relative_posix,
    report_counter_comparison,
    resolve_path,
    write_baseline_records,
)
from scripts.process_runner import ProcessRunnerError, run_process

TAG = '[DEAD_CODE]'
DEFAULT_BASELINE = '.vulture-baseline.json'
DEFAULT_MIN_CONFIDENCE = 60
DEFAULT_PATHS: tuple[str, ...] = ('src', 'scripts', 'examples')
LINE_PATTERN = re.compile(
    r'^(?P<path>.+):(?P<line>\d+): (?P<message>.+?) '
    r'\((?P<confidence>\d+)% confidence\)$'
)


@dataclass(frozen=True, order=True)
class VultureIdentity:
    """Stable Vulture finding identity independent of line numbers."""

    path: str
    symbol: str
    message: str

    def to_record(self, count: int) -> dict[str, object]:
        """Serialize one identity with its expected occurrence count."""
        return {
            'path': self.path,
            'symbol': self.symbol,
            'message': self.message,
            'count': count,
        }

    def render(self) -> str:
        """Render a concise diagnostic label."""
        return f'{self.path}::{self.symbol}: {self.message}'


def parse_vulture_output(
    stdout: str,
    root: Path,
) -> Counter[VultureIdentity]:
    """Parse Vulture diagnostic lines into counted stable identities."""
    span_cache: dict[Path, list[ScopeSpan]] = {}
    counts: Counter[VultureIdentity] = Counter()
    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = LINE_PATTERN.match(line)
        if match is None:
            raise GateBaselineError(
                f'unexpected vulture output line: {line!r}'
            )
        rel_path = relative_posix(match.group('path'), root)
        row = int(match.group('line'))
        symbol = enclosing_symbol_for_line(root / rel_path, row, span_cache)
        identity = VultureIdentity(
            path=rel_path,
            symbol=symbol,
            message=match.group('message').strip(),
        )
        counts[identity] += 1
    return counts


def build_command(paths: Sequence[str], min_confidence: int) -> list[str]:
    """Return the canonical read-only Vulture invocation."""
    return [
        'uv',
        'run',
        '--locked',
        '--no-sync',
        'vulture',
        '--min-confidence',
        str(min_confidence),
        *paths,
    ]


def collect_findings(
    root: Path,
    paths: Sequence[str],
    min_confidence: int,
) -> tuple[Counter[VultureIdentity], int]:
    """Run Vulture read-only and map native exit codes explicitly."""
    command = build_command(paths, min_confidence)
    try:
        result = run_process(
            command,
            cwd=root,
            check=False,
            encoding_errors='replace',
        )
    except ProcessRunnerError as err:
        raise GateBaselineError(f'cannot run vulture: {err}') from err
    if result.returncode not in {0, 3}:
        detail = result.stderr.strip() or result.stdout.strip()
        raise GateBaselineError(
            f'vulture exited {result.returncode} '
            f'(native_exit_code={result.returncode}): {detail}'
        )
    if result.stderr.strip():
        raise GateBaselineError(
            f'vulture reported error output '
            f'(native_exit_code={result.returncode}): {result.stderr.strip()}'
        )
    findings = parse_vulture_output(result.stdout, root)
    if result.returncode == 3 and not findings:
        raise GateBaselineError(
            'vulture exited 3 with no parseable findings (native_exit_code=3)'
        )
    if result.returncode == 0 and findings:
        raise GateBaselineError(
            'vulture exited 0 despite reporting findings (native_exit_code=0)'
        )
    return findings, result.returncode


def _parse_entry(entry: object) -> tuple[VultureIdentity, int]:
    """Validate and parse one serialized Vulture baseline entry."""
    if not isinstance(entry, dict):
        raise GateBaselineError('baseline entry must be an object')
    path = entry.get('path')
    symbol = entry.get('symbol')
    message = entry.get('message')
    count = entry.get('count')
    if (
        not isinstance(path, str)
        or not isinstance(symbol, str)
        or not isinstance(message, str)
        or type(count) is not int
        or count <= 0
    ):
        raise GateBaselineError(f'invalid baseline entry: {entry!r}')
    return VultureIdentity(path, symbol, message), count


def _build_counts(entries: Sequence[object]) -> Counter[VultureIdentity]:
    """Validate and index parsed Vulture baseline entries."""
    counts: Counter[VultureIdentity] = Counter()
    for entry in entries:
        identity, count = _parse_entry(entry)
        if identity in counts:
            raise GateBaselineError(
                f'duplicate baseline identity: {identity.render()}'
            )
        counts[identity] = count
    return counts


def parse_baseline_text(
    raw_text: str,
    source_label: str,
) -> Counter[VultureIdentity]:
    """Parse and validate Vulture baseline JSON text."""
    return _build_counts(parse_baseline_entries(raw_text, source_label))


def load_baseline(baseline_path: Path) -> Counter[VultureIdentity]:
    """Load and validate the committed Vulture identity baseline JSON."""
    return _build_counts(read_baseline_entries(baseline_path))


def build_parser() -> argparse.ArgumentParser:
    """Build CLI parser for the Vulture dead-code gate."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--min-confidence',
        type=int,
        default=DEFAULT_MIN_CONFIDENCE,
        help=(
            'Minimum Vulture confidence threshold '
            f'(default: {DEFAULT_MIN_CONFIDENCE}).'
        ),
    )
    parser.add_argument(
        '--baseline',
        type=Path,
        default=Path(DEFAULT_BASELINE),
        help=f'Identity baseline JSON path (default: {DEFAULT_BASELINE}).',
    )
    parser.add_argument(
        '--paths',
        nargs='+',
        default=list(DEFAULT_PATHS),
        help='Repository paths to inspect.',
    )
    parser.add_argument(
        '--write-baseline',
        action='store_true',
        help='Write current findings to baseline during adoption or cleanup.',
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Execute the Vulture identity-baseline gate."""
    args = build_parser().parse_args(argv)
    if not 0 <= args.min_confidence <= 100:
        sys.stderr.write(
            f'ERROR {TAG}: --min-confidence must be between 0 and 100\n'
        )
        return 2
    root = Path.cwd()
    baseline_path = resolve_path(args.baseline, root)
    try:
        current, native_rc = collect_findings(
            root, args.paths, args.min_confidence
        )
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
    return report_counter_comparison(
        current,
        baseline,
        tag=TAG,
        title='unused-definition or unreachable-code policy violations',
        render=lambda identity: identity.render(),
        native_exit_code=native_rc,
    )


if __name__ == '__main__':
    raise SystemExit(main())
