"""Mode execution of the max-lines command.

Ordinary evaluation, ``--check-inventory``, ``--write-inventory`` and the
one-time ``--write-baseline`` bootstrap all evaluate the complete tracked
set through one classifier. The entrypoint parses arguments and prints; this
module decides the exit status and writes only the artifact a mode names.
"""

from __future__ import annotations

import argparse

from harness.max_lines.baseline import bootstrap_payload, validate_baseline
from harness.max_lines.classification import evaluate
from harness.max_lines.model import (
    BASELINE_NAME,
    INVENTORY_PATH,
    ConfigError,
    Outcome,
)
from harness.max_lines.policy import load_policy, parse_baseline
from harness.max_lines.report import render_inventory
from harness.max_lines.repository import (
    history_commits,
    read_artifact,
    repo_root,
    write_artifact,
)


def execute(args: argparse.Namespace) -> tuple[int, Outcome]:
    root = repo_root()
    policy = load_policy(root)
    raw_selectors = tuple(args.selectors)
    artifact = (
        args.check_inventory or args.write_inventory or args.write_baseline
    )
    if artifact and raw_selectors:
        raise ConfigError(
            f'artifact modes reject positional selectors: {raw_selectors[0]}'
        )
    if args.write_baseline:
        if history_commits(root, None):
            raise ConfigError('a baseline already exists in Git history')
        outcome = evaluate(root, policy, [], ())
        if outcome.errors:
            return 2, outcome
        payload = bootstrap_payload(outcome.evaluated)
        write_artifact(root, BASELINE_NAME, payload)
        return 0, evaluate(root, policy, parse_baseline(payload), ())
    current = read_artifact(root, BASELINE_NAME)
    baseline = parse_baseline(current) if current else []
    outcome = evaluate(root, policy, baseline, raw_selectors)
    outcome.violations.extend(
        validate_baseline(root, current, policy, outcome.evaluated)
    )
    entries = {entry.path: entry for entry in baseline}
    expected = render_inventory(outcome.records, entries).encode('utf-8')
    if args.write_inventory:
        write_artifact(root, INVENTORY_PATH, expected)
    if args.write_inventory or args.check_inventory or policy[2]:
        actual = read_artifact(root, INVENTORY_PATH) or b''
        if actual != expected:
            outcome.violations.append(
                'inventory is stale; regenerate with --write-inventory'
            )
    return (2 if outcome.errors else 1 if outcome.violations else 0), outcome
