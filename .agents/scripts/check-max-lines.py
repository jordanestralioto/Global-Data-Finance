"""Portable max-lines gate: one dependency-free evaluation of Git-tracked
files with role-based limits (production 400, test 1000, documentation 500),
a strict version-1 `.max-lines.toml` policy, a non-growing
`.max-lines-baseline.json`, and deterministic text or JSON reports.

The implementation lives in the `harness/max_lines` package of the harness
base directory, which every projection carries; this entrypoint puts its
own projection root on the import path, so it runs with a bare interpreter.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from harness.max_lines.command import execute
from harness.max_lines.model import ConfigError, Outcome
from harness.max_lines.report import render_report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog='check-max-lines')
    parser.add_argument('--format', choices=('text', 'json'), default='text')
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--check-inventory', action='store_true')
    modes.add_argument('--write-inventory', action='store_true')
    modes.add_argument('--write-baseline', action='store_true')
    parser.add_argument('selectors', nargs='*', metavar='PATH')
    args = parser.parse_args(argv)
    try:
        code, outcome = execute(args)
    except ConfigError as exc:
        code, outcome = 2, Outcome(errors=[str(exc)])
    for message in (*outcome.violations, *outcome.errors):
        print(message, file=sys.stderr)
    report = render_report(args.format, outcome, code)
    if report:
        print(report)
    return code


if __name__ == '__main__':
    raise SystemExit(main())
