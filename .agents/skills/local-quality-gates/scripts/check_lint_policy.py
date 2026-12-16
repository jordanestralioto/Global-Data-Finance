#!/usr/bin/env python3
"""Fail when a linter's effective policy differs from its committed snapshot.

A structural lint limit is only as strong as the configuration that sets it.
Raising a threshold, deselecting a rule, adding a per-file ignore or excluding
a path lets every lint gate pass without changing the code, and no diff
scanner sees it. This gate runs the linter's own print-config command, such as
``ruff check --show-settings src/app.py`` or
``eslint --print-config src/index.ts``, and compares its output with a
snapshot committed during adoption. The repository's absolute path becomes
``<root>``, so the snapshot is portable between machines.

Usage, from the repository root::

    python check_lint_policy.py --snapshot .lint-policy.snapshot \
        [--drop REGEX ...] [--write] -- <print-config command>

Exit codes: 0 when the policy matches the snapshot, 1 when it differs (the
diff names each changed setting), 2 when the command, the snapshot or the
arguments cannot be used. ``--write`` records the current policy; use it only
during adoption or in a reviewed policy change, never to make a gate pass.

Zero external dependencies (Python 3.10+ standard library only).
"""

from __future__ import annotations

import argparse
import difflib
import re
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

TAG = '[LINT_POLICY]'
ROOT_PLACEHOLDER = '<root>'
SEPARATOR = '--'
RESOLUTION = (
    '\nResolution: restore the configuration. A deliberate policy change '
    'updates the snapshot in the same reviewed commit; loosening a rule, a '
    'threshold, an ignore or an exclusion needs explicit approval.\n'
)


class PolicyError(Exception):
    """Raised when the effective policy or its snapshot cannot be used."""


def split_command(argv: Sequence[str]) -> tuple[list[str], list[str]]:
    """Split the gate options from the print-config command after ``--``."""
    arguments = list(argv)
    if SEPARATOR not in arguments:
        return arguments, []
    index = arguments.index(SEPARATOR)
    return arguments[:index], arguments[index + 1 :]


def normalize(
    text: str, root: Path, drop: Sequence[re.Pattern[str]] = ()
) -> str:
    """Return the policy with the root replaced and dropped lines removed.

    Trailing whitespace and trailing blank lines are not policy, so neither
    can make two equal policies differ.
    """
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
    """Compile the ``--drop`` expressions, rejecting an invalid one."""
    try:
        return [re.compile(pattern) for pattern in patterns]
    except re.error as err:
        raise PolicyError(f'invalid --drop pattern: {err}') from err


def read_policy(command: Sequence[str], root: Path) -> str:
    """Run the print-config command in ``root`` and return its output."""
    try:
        result = subprocess.run(
            list(command),
            cwd=root,
            capture_output=True,
            encoding='utf-8',
            errors='replace',
            check=False,
        )
    except OSError as err:
        raise PolicyError(f'cannot run {command[0]}: {err}') from err
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip()
        raise PolicyError(f'{command[0]} exited {result.returncode}: {detail}')
    return result.stdout


def effective_policy(
    command: Sequence[str], drop: Sequence[re.Pattern[str]], root: Path
) -> str:
    """Return the normalized policy, rejecting a command that printed none."""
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
    sys.stderr.write(f'ERROR {TAG}: {message}\n')
    return 2


def write_snapshot(snapshot: Path, policy: str) -> int:
    """Record the policy as the snapshot to review and commit."""
    try:
        snapshot.write_text(policy, encoding='utf-8')
    except OSError as err:
        return _error(f'cannot write {snapshot}: {err}')
    sys.stdout.write(
        f'WROTE {TAG}: {snapshot}; review its diff before committing it.\n'
    )
    return 0


def check_snapshot(snapshot: Path, policy: str, root: Path) -> int:
    """Compare the policy with the snapshot and report the outcome."""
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
    """Describe the gate options that precede the ``--`` separator."""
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
        help='committed snapshot of the effective policy',
    )
    parser.add_argument(
        '--drop',
        action='append',
        default=[],
        metavar='REGEX',
        help=(
            'omit output lines that match REGEX, such as a cache path '
            'outside the repository; repeat for each expression'
        ),
    )
    parser.add_argument(
        '--write',
        action='store_true',
        help=(
            'record the current policy as the snapshot, only during adoption '
            'or in a reviewed policy change'
        ),
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the gate and return its exit code."""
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
    sys.exit(main())
