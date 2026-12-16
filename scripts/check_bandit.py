#!/usr/bin/env python3
"""Enforce Bandit SAST scans with an identity baseline and fail-closed errors.

Runs read-only ``bandit`` with ``--ignore-nosec`` across ``src``, ``scripts``,
and ``examples``. Each finding is identified by repository-relative path,
Bandit test ID, innermost enclosing AST symbol, and normalized message.

Any finding identity occurring more often than recorded in
``.bandit-baseline.json`` fails (exit 1). Stale baseline entries also fail
(exit 1) so accepted security exceptions stay minimal. Parse errors reported in
Bandit's JSON ``errors`` array, execution failures, or schema errors fail
closed with exit 2.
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
    enclosing_symbol_for_line,
    guard_counter_baseline_growth,
    normalize_message,
    parse_baseline_entries,
    read_baseline_entries,
    relative_posix,
    report_counter_comparison,
    resolve_path,
    write_baseline_records,
)
from scripts.process_runner import ProcessRunnerError, run_process

TAG = '[BANDIT]'
DEFAULT_BASELINE = '.bandit-baseline.json'
DEFAULT_PATHS: tuple[str, ...] = ('src', 'scripts', 'examples')


@dataclass(frozen=True, order=True)
class BanditIdentity:
    """Stable Bandit finding identity independent of line numbers."""

    path: str
    code: str
    symbol: str
    message: str

    def to_record(self, count: int) -> dict[str, object]:
        """Serialize one identity with its expected occurrence count."""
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


def parse_bandit_payload(
    raw_json: str,
    root: Path,
) -> Counter[BanditIdentity]:
    """Parse Bandit JSON output, failing closed on any scan/parse error."""
    try:
        payload = json.loads(raw_json)
    except json.JSONDecodeError as err:
        raise GateBaselineError(f'invalid bandit JSON output: {err}') from err
    if (
        not isinstance(payload, dict)
        or not isinstance(payload.get('errors'), list)
        or not isinstance(payload.get('results'), list)
    ):
        raise GateBaselineError('bandit JSON output missing errors/results')
    errors = payload['errors']
    if errors:
        summary = '; '.join(
            f'{item.get("filename", "<unknown>")}: '
            f'{item.get("reason", "unknown error")}'
            for item in errors
            if isinstance(item, dict)
        )
        detail = summary if summary else repr(errors)
        raise GateBaselineError(f'bandit reported scan errors: {detail}')
    span_cache: dict[Path, list[ScopeSpan]] = {}
    counts: Counter[BanditIdentity] = Counter()
    for item in payload['results']:
        if not isinstance(item, dict):
            raise GateBaselineError('bandit result entry must be an object')
        filename = item.get('filename')
        code = item.get('test_id')
        message = item.get('issue_text')
        row = item.get('line_number')
        if (
            not isinstance(filename, str)
            or not isinstance(code, str)
            or not isinstance(message, str)
            or type(row) is not int
        ):
            raise GateBaselineError(f'incomplete bandit finding: {item!r}')
        rel_path = relative_posix(filename, root)
        symbol = enclosing_symbol_for_line(root / rel_path, row, span_cache)
        identity = BanditIdentity(
            path=rel_path,
            code=code,
            symbol=symbol,
            message=normalize_message(message),
        )
        counts[identity] += 1
    return counts


def build_command(paths: Sequence[str]) -> list[str]:
    """Return the canonical read-only Bandit invocation."""
    return [
        'uv',
        'run',
        '--locked',
        '--no-sync',
        'bandit',
        '--ignore-nosec',
        '-q',
        '-r',
        '-f',
        'json',
        *paths,
    ]


def collect_findings(
    root: Path,
    paths: Sequence[str],
) -> tuple[Counter[BanditIdentity], int]:
    """Run Bandit read-only with ``--ignore-nosec`` and return findings."""
    command = build_command(paths)
    try:
        result = run_process(
            command,
            cwd=root,
            check=False,
            encoding_errors='replace',
        )
    except ProcessRunnerError as err:
        raise GateBaselineError(f'cannot run bandit: {err}') from err
    if result.returncode not in {0, 1}:
        detail = result.stderr.strip() or result.stdout.strip()
        raise GateBaselineError(f'bandit exited {result.returncode}: {detail}')
    findings = parse_bandit_payload(result.stdout, root)
    if result.returncode == 1 and not findings:
        raise GateBaselineError(
            'bandit exited 1 with no reported findings (native_exit_code=1)'
        )
    if result.returncode == 0 and findings:
        raise GateBaselineError(
            'bandit exited 0 despite reported findings (native_exit_code=0)'
        )
    return findings, result.returncode


def _parse_entry(entry: object) -> tuple[BanditIdentity, int]:
    """Validate and parse one serialized Bandit baseline entry."""
    if not isinstance(entry, dict):
        raise GateBaselineError('baseline entry must be an object')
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
        raise GateBaselineError(f'invalid baseline entry: {entry!r}')
    return BanditIdentity(path, code, symbol, message), count


def _build_counts(entries: Sequence[object]) -> Counter[BanditIdentity]:
    """Validate and index parsed Bandit baseline entries."""
    counts: Counter[BanditIdentity] = Counter()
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
) -> Counter[BanditIdentity]:
    """Parse and validate Bandit baseline JSON text."""
    return _build_counts(parse_baseline_entries(raw_text, source_label))


def load_baseline(baseline_path: Path) -> Counter[BanditIdentity]:
    """Load and validate the committed Bandit identity baseline JSON."""
    return _build_counts(read_baseline_entries(baseline_path))


def build_parser() -> argparse.ArgumentParser:
    """Build CLI parser for the Bandit SAST gate."""
    parser = argparse.ArgumentParser(description=__doc__)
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
    """Execute the Bandit identity-baseline gate."""
    args = build_parser().parse_args(argv)
    root = Path.cwd()
    baseline_path = resolve_path(args.baseline, root)
    try:
        current, native_rc = collect_findings(root, args.paths)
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
        title='Bandit SAST policy violations',
        render=lambda identity: identity.render(),
        native_exit_code=native_rc,
    )


if __name__ == '__main__':
    raise SystemExit(main())
