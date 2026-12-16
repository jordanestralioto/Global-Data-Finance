#!/usr/bin/env python3
"""Prevent silent growth of committed quality-gate baseline files.

Protects the repository's identity baselines against adding new findings,
raising finding counts or complexity caps, deleting tracked baselines, or
reintroducing previously removed baselines.

In local mode (default), inspects staged index changes and working-tree edits
against ``HEAD``, and when the working tree matches ``HEAD`` inspects the
pushed ``PRE_COMMIT_FROM_REF..PRE_COMMIT_TO_REF`` range or ``HEAD^1..HEAD``.
In range mode (``--range A..B`` or ``A...B``), inspects the net change from
the range base (or from initial adoption when created inside the range) to the
range target.

Exit codes: 0 when no baseline grew, 1 when a baseline expanded or was removed
or reintroduced, 2 on Git, I/O, or baseline schema errors.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

if __package__ in {None, ''}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import (
    check_bandit,
    check_complexipy,
    check_ruff_strict,
    check_vulture,
)
from scripts.baseline_ratchet_git import (
    detect_push_range,
    ensure_git_repo,
    existed_in_history,
    first_creation_commit,
    parse_gitleaks_text,
    read_commit_blob,
    read_index_blob,
    read_worktree,
    resolve_optional_commit,
)
from scripts.gate_baseline import GateBaselineError
from scripts.git_changes import (
    GitInspectionError,
    range_base_revision,
    range_target_revision,
)

TAG = '[BASELINE_RATCHET]'


@dataclass(frozen=True)
class BaselineSpec:
    """One baseline file tracked by the non-growing ratchet."""

    path: str
    kind: str


DEFAULT_BASELINES: tuple[BaselineSpec, ...] = (
    BaselineSpec('.ruff-strict-baseline.json', 'ruff-strict'),
    BaselineSpec('.complexipy-baseline.json', 'complexipy'),
    BaselineSpec('.vulture-baseline.json', 'vulture'),
    BaselineSpec('.bandit-baseline.json', 'bandit'),
    BaselineSpec('.gitleaks-history-baseline.json', 'gitleaks-history'),
)


def _parse_counter_kind(
    kind: str, raw_text: str, source_label: str
) -> Counter[str]:
    """Parse one counter-based baseline into rendered identity counts."""
    if kind == 'ruff-strict':
        parsed_ruff = check_ruff_strict.parse_baseline_text(
            raw_text, source_label
        )
        return Counter({item.render(): n for item, n in parsed_ruff.items()})
    if kind == 'vulture':
        parsed_vulture = check_vulture.parse_baseline_text(
            raw_text, source_label
        )
        return Counter(
            {item.render(): n for item, n in parsed_vulture.items()}
        )
    if kind == 'bandit':
        parsed_bandit = check_bandit.parse_baseline_text(
            raw_text, source_label
        )
        return Counter({item.render(): n for item, n in parsed_bandit.items()})
    if kind == 'gitleaks-history':
        return parse_gitleaks_text(raw_text, source_label)
    raise GateBaselineError(f'unsupported baseline kind: {kind}')


def _validate_text(spec: BaselineSpec, raw_text: str, label: str) -> None:
    """Validate baseline JSON text strictly against its schema."""
    if spec.kind == 'complexipy':
        check_complexipy.parse_baseline_text(raw_text, label)
    else:
        _parse_counter_kind(spec.kind, raw_text, label)


def _compare_complexipy(
    spec: BaselineSpec,
    previous_text: str,
    current_text: str,
    context: str,
) -> list[str]:
    """Reject added identities, higher counts, or higher complexity caps."""
    prev = check_complexipy.parse_baseline_text(
        previous_text, f'{spec.path} (previous)'
    )
    curr = check_complexipy.parse_baseline_text(
        current_text, f'{spec.path} (current)'
    )
    violations: list[str] = []
    for identity in sorted(curr):
        curr_rec = curr[identity]
        prev_rec = prev.get(identity)
        if prev_rec is None:
            violations.append(
                f'+ ADDED ({curr_rec.count}, '
                f'max_complexity={curr_rec.max_complexity}): '
                f'{spec.path} ({context}): {identity.render()}'
            )
            continue
        if curr_rec.count > prev_rec.count:
            violations.append(
                f'+ COUNT_GREW ({prev_rec.count} -> {curr_rec.count}): '
                f'{spec.path} ({context}): {identity.render()}'
            )
        if curr_rec.max_complexity > prev_rec.max_complexity:
            violations.append(
                f'+ CAP_GREW (max_complexity {prev_rec.max_complexity} -> '
                f'{curr_rec.max_complexity}): '
                f'{spec.path} ({context}): {identity.render()}'
            )
    return violations


def _compare_counters(
    spec: BaselineSpec,
    previous_text: str,
    current_text: str,
    context: str,
) -> list[str]:
    """Reject added finding identities or increased occurrence counts."""
    prev = _parse_counter_kind(
        spec.kind, previous_text, f'{spec.path} (previous)'
    )
    curr = _parse_counter_kind(
        spec.kind, current_text, f'{spec.path} (current)'
    )
    violations: list[str] = []
    for label in sorted(curr):
        prev_count = prev.get(label, 0)
        curr_count = curr[label]
        if prev_count == 0:
            violations.append(
                f'+ ADDED ({curr_count}): {spec.path} ({context}): {label}'
            )
        elif curr_count > prev_count:
            violations.append(
                f'+ COUNT_GREW ({prev_count} -> {curr_count}): '
                f'{spec.path} ({context}): {label}'
            )
    return violations


def compare_transition(
    root: Path,
    spec: BaselineSpec,
    previous_text: str | None,
    current_text: str | None,
    *,
    context: str,
    history_rev: str | None,
) -> list[str]:
    """Enforce non-growing ratchet rules across one baseline transition."""
    if previous_text == current_text:
        if current_text is not None:
            _validate_text(spec, current_text, f'{spec.path} ({context})')
        return []
    if previous_text is None:
        if current_text is None:
            return []
        _validate_text(spec, current_text, f'{spec.path} ({context})')
        if existed_in_history(root, history_rev, spec.path):
            return [
                f'{spec.path} ({context}): baseline reintroduced after '
                'historical removal'
            ]
        return []
    if current_text is None:
        return [f'{spec.path} ({context}): baseline file removed']
    if spec.kind == 'complexipy':
        return _compare_complexipy(spec, previous_text, current_text, context)
    return _compare_counters(spec, previous_text, current_text, context)


def _check_spec_range(
    root: Path, spec: BaselineSpec, base_rev: str, target_rev: str
) -> list[str]:
    """Validate one baseline across ``base_rev..target_rev``."""
    base_text = read_commit_blob(root, base_rev, spec.path)
    target_text = read_commit_blob(root, target_rev, spec.path)
    if base_text is not None:
        return compare_transition(
            root,
            spec,
            base_text,
            target_text,
            context=f'{base_rev[:12]}..{target_rev[:12]}',
            history_rev=base_rev,
        )
    if target_text is None:
        return []
    if existed_in_history(root, base_rev, spec.path):
        _validate_text(spec, target_text, f'{spec.path} ({target_rev[:12]})')
        return [
            f'{spec.path} ({base_rev[:12]}..{target_rev[:12]}): baseline '
            'reintroduced after historical removal'
        ]
    first_commit = first_creation_commit(root, base_rev, target_rev, spec.path)
    if first_commit is None or first_commit == target_rev:
        _validate_text(spec, target_text, f'{spec.path} ({target_rev[:12]})')
        return []
    first_text = read_commit_blob(root, first_commit, spec.path)
    return compare_transition(
        root,
        spec,
        first_text,
        target_text,
        context=f'{first_commit[:12]}..{target_rev[:12]}',
        history_rev=first_commit,
    )


def check_range(
    root: Path,
    revision_range: str,
    specs: Sequence[BaselineSpec] = DEFAULT_BASELINES,
) -> list[str]:
    """Validate all managed baselines over an explicit Git revision range."""
    ensure_git_repo(root)
    base_rev = range_base_revision(revision_range, root)
    target_rev = range_target_revision(revision_range, root)
    violations: list[str] = []
    for spec in specs:
        violations.extend(_check_spec_range(root, spec, base_rev, target_rev))
    return violations


def _check_spec_local(
    root: Path,
    spec: BaselineSpec,
    head_rev: str | None,
    parent_rev: str | None,
    push_range: tuple[str, str] | None,
) -> list[str]:
    """Validate one managed baseline across staged, worktree, and HEAD."""
    wt_text = read_worktree(root / spec.path)
    index_text = read_index_blob(root, spec.path)
    head_text = read_commit_blob(root, head_rev, spec.path)
    violations: list[str] = []
    if index_text != head_text:
        violations.extend(
            compare_transition(
                root,
                spec,
                head_text,
                index_text,
                context='HEAD..staged',
                history_rev=head_rev,
            )
        )
    if wt_text != head_text and wt_text != index_text:
        violations.extend(
            compare_transition(
                root,
                spec,
                head_text,
                wt_text,
                context='HEAD..working-tree',
                history_rev=head_rev,
            )
        )
    if index_text == head_text and wt_text == head_text:
        if push_range is not None:
            violations.extend(
                _check_spec_range(root, spec, push_range[0], push_range[1])
            )
        elif head_rev is not None and parent_rev is not None:
            parent_text = read_commit_blob(root, parent_rev, spec.path)
            violations.extend(
                compare_transition(
                    root,
                    spec,
                    parent_text,
                    head_text,
                    context=f'{parent_rev[:12]}..{head_rev[:12]}',
                    history_rev=parent_rev,
                )
            )
        elif wt_text is not None:
            _validate_text(spec, wt_text, f'{spec.path} (initial)')
    return violations


def check_local(
    root: Path,
    specs: Sequence[BaselineSpec] = DEFAULT_BASELINES,
    environ: Mapping[str, str] | None = None,
) -> list[str]:
    """Validate all managed baselines in the local checkout and commit."""
    ensure_git_repo(root)
    env = os.environ if environ is None else environ
    head_rev = resolve_optional_commit(root, 'HEAD')
    parent_rev = (
        resolve_optional_commit(root, 'HEAD^1')
        if head_rev is not None
        else None
    )
    push_range = detect_push_range(root, env)
    violations: list[str] = []
    for spec in specs:
        violations.extend(
            _check_spec_local(root, spec, head_rev, parent_rev, push_range)
        )
    return violations


def build_parser() -> argparse.ArgumentParser:
    """Build CLI parser for the non-growing baseline ratchet gate."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--range',
        dest='revision_range',
        help='Inspect an explicit Git A..B or A...B revision range.',
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the non-growing baseline ratchet gate."""
    args = build_parser().parse_args(argv)
    root = Path.cwd()
    try:
        violations = (
            check_range(root, args.revision_range)
            if args.revision_range
            else check_local(root)
        )
    except (GitInspectionError, GateBaselineError) as err:
        sys.stderr.write(f'ERROR {TAG}: {err}\n')
        return 2
    if not violations:
        sys.stdout.write(
            f'PASS {TAG}: {len(DEFAULT_BASELINES)} managed baselines did not '
            'grow.\n'
        )
        return 0
    sys.stderr.write(f'FAIL {TAG}: baseline growth or removal detected:\n')
    for violation in violations:
        sys.stderr.write(f'  {violation}\n')
    sys.stderr.write(
        '\nResolution: restore the baseline file and fix the new finding in '
        'code. Baselines may only shrink as debt is resolved; deliberate '
        'debt-policy changes require explicit review and approval.\n'
    )
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
