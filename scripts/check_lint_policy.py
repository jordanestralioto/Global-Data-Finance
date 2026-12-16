#!/usr/bin/env python3
"""Fail when a linter's effective policy differs from its committed snapshot.

A structural lint limit is only as strong as the configuration that sets it.
Raising a threshold, deselecting a rule, adding a per-file ignore, or excluding
a path lets every lint gate pass without changing code, and no diff scanner
sees it. This gate runs the linter's print-config command, normalizes the
repository root to ``<root>``, and compares the output with a committed
snapshot.

Exit codes: 0 when the policy matches the snapshot, 1 when it differs, 2 when
the command, snapshot, or arguments cannot be used.
"""

from __future__ import annotations

import argparse
import difflib
import re
import sys
from collections.abc import Sequence
from pathlib import Path

if __package__ in {None, ''}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.process_runner import ProcessRunnerError, run_process

TAG = '[LINT_POLICY]'
ROOT_PLACEHOLDER = '<root>'
SEPARATOR = '--'
RESOLUTION = (
    '\nResolution: restore the configuration. A deliberate policy change '
    'updates the snapshot in the same reviewed commit; loosening a rule, a '
    'threshold, an ignore, or an exclusion needs explicit approval.\n'
)


class PolicyError(Exception):
    """Raised when the effective policy or its snapshot cannot be used."""


def split_command(argv: Sequence[str]) -> tuple[list[str], list[str]]:
    """Split gate options from the print-config command after ``--``."""
    arguments = list(argv)
    if SEPARATOR not in arguments:
        return arguments, []
    index = arguments.index(SEPARATOR)
    return arguments[:index], arguments[index + 1 :]


def normalize(
    text: str,
    root: Path,
    drop: Sequence[re.Pattern[str]] = (),
) -> str:
    """Return normalized policy text with root replaced and drops omitted."""
    forms = sorted({str(root), str(root.resolve())}, key=len, reverse=True)
    kept: list[str] = []
    for raw in text.splitlines():
        line = raw.rstrip()
        for form in forms:
            line = line.replace(form, ROOT_PLACEHOLDER)
        if not any(pattern.search(line) for pattern in drop):
            kept.append(line)
    while kept and not kept[-1]:
        kept.pop()
    return ''.join(f'{line}\n' for line in kept)


def compile_patterns(patterns: Sequence[str]) -> list[re.Pattern[str]]:
    """Compile ``--drop`` regular expressions, rejecting invalid syntax."""
    try:
        return [re.compile(pattern) for pattern in patterns]
    except re.error as err:
        raise PolicyError(f'invalid --drop pattern: {err}') from err


def read_policy(command: Sequence[str], root: Path) -> str:
    """Run the print-config command in ``root`` and return its stdout."""
    try:
        result = run_process(
            list(command),
            cwd=root,
            check=False,
            encoding_errors='replace',
        )
    except ProcessRunnerError as err:
        raise PolicyError(f'cannot run {command[0]}: {err}') from err
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip()
        raise PolicyError(f'{command[0]} exited {result.returncode}: {detail}')
    return result.stdout


def effective_policy(
    command: Sequence[str],
    drop: Sequence[re.Pattern[str]],
    root: Path,
) -> str:
    """Return normalized effective policy, rejecting empty output."""
    policy = normalize(read_policy(command, root), root, drop)
    if not policy:
        raise PolicyError(f'{command[0]} printed no policy')
    return policy


def policy_diff(expected: str, actual: str, snapshot: str) -> list[str]:
    """Return the unified diff from the snapshot to the effective policy."""
    return list(
        difflib.unified_diff(
            expected.splitlines(),
            actual.splitlines(),
            fromfile=snapshot,
            tofile='effective policy',
            lineterm='',
        )
    )


def _error(message: str) -> int:
    """Write an infrastructure error diagnostic and return exit code 2."""
    sys.stderr.write(f'ERROR {TAG}: {message}\n')
    return 2


def write_snapshot(snapshot: Path, policy: str) -> int:
    """Record the normalized policy snapshot for review and adoption."""
    try:
        snapshot.write_text(policy, encoding='utf-8')
    except OSError as err:
        return _error(f'cannot write {snapshot}: {err}')
    sys.stdout.write(
        f'WROTE {TAG}: {snapshot}; review its diff before committing it.\n'
    )
    return 0


def check_snapshot(snapshot: Path, policy: str, root: Path) -> int:
    """Compare effective policy against the committed snapshot."""
    try:
        expected = normalize(snapshot.read_text(encoding='utf-8'), root)
    except (OSError, UnicodeDecodeError) as err:
        return _error(
            f'cannot read {snapshot} ({err}); create it with --write during '
            'adoption'
        )
    diff = policy_diff(expected, policy, str(snapshot))
    if not diff:
        sys.stdout.write(
            f'PASS {TAG}: the effective policy matches {snapshot}\n'
        )
        return 0
    sys.stderr.write(
        f'FAIL {TAG}: the effective lint policy differs from {snapshot}:\n'
    )
    sys.stderr.write(''.join(f'{line}\n' for line in diff))
    sys.stderr.write(RESOLUTION)
    return 1


def build_parser() -> argparse.ArgumentParser:
    """Build the argument parser for options before ``--``."""
    parser = argparse.ArgumentParser(
        description='Compare the effective lint policy with its snapshot.',
        usage=(
            '%(prog)s --snapshot PATH [--drop REGEX] [--write] -- COMMAND ...'
        ),
    )
    parser.add_argument(
        '--snapshot',
        required=True,
        type=Path,
        help='Committed snapshot of the effective policy.',
    )
    parser.add_argument(
        '--drop',
        action='append',
        default=[],
        metavar='REGEX',
        help='Omit output lines matching REGEX; repeat as needed.',
    )
    parser.add_argument(
        '--write',
        action='store_true',
        help='Record the current policy snapshot during adoption or review.',
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the lint-policy snapshot gate and return its exit code."""
    options, command = split_command(sys.argv[1:] if argv is None else argv)
    args = build_parser().parse_args(options)
    if not command:
        return _error('missing the print-config command after --')
    root = Path.cwd()
    try:
        policy = effective_policy(command, compile_patterns(args.drop), root)
    except PolicyError as err:
        return _error(str(err))
    if args.write:
        return write_snapshot(args.snapshot, policy)
    return check_snapshot(args.snapshot, policy, root)


if __name__ == '__main__':
    raise SystemExit(main())
