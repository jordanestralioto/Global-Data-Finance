"""Deterministic readiness gate for spec-driven OpenSpec changes.

The gate has four deliberately separate contracts:

* ``artifact`` validates only the artifact produced by one ``opsx:continue``;
* ``bundle`` validates the complete apply-ready documentation set;
* ``apply`` proves implementation and state-bound mechanical evidence;
* ``completion`` repeats ``bundle`` and proves implementation completion.

Repository-specific values live in ``openspec/handoff.json``.  Unsupported
schemas, invalid configuration and unresolved explicit targets are errors;
the gate never turns those conditions into an empty successful run.

This module owns the four check registries, target resolution and the
command line. ``handoff_config`` holds the repository context and
``handoff_documents`` the parsed change; the checks live in
``handoff_artifacts``, ``handoff_design``, ``handoff_tasks``,
``handoff_traceability``, ``handoff_evidence`` and ``handoff_semantic``.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from pathlib import Path

from harness import handoff_config
from harness.change_manifest import NON_CHANGE_DIRS
from harness.handoff_artifacts import (
    check_decision_source,
    check_placeholders,
    check_proposal,
    check_required_artifacts,
    check_schema,
    check_specs,
)
from harness.handoff_config import ERROR
from harness.handoff_design import check_design, check_glossary_coverage
from harness.handoff_documents import (
    ChangeDocs,
    Finding,
    deduplicate,
    load_change,
)
from harness.handoff_evidence import (
    check_delta_sync_state,
    check_evidence,
    check_supervised_behavioral_evidence,
)
from harness.handoff_semantic import check_semantic_evidence
from harness.handoff_tasks import (
    check_all_tasks_done,
    check_completed_paths_exist,
    check_tasks,
)
from harness.handoff_traceability import check_traceability

ARTIFACT_CHECKS: dict[
    str, tuple[Callable[[ChangeDocs], list[Finding]], ...]
] = {
    'proposal': (check_schema, check_proposal),
    'specs': (check_schema, check_specs),
    'design': (check_schema, check_design, check_glossary_coverage),
    'tasks': (check_schema, check_tasks, check_traceability),
}
BUNDLE_CHECKS = (
    check_schema,
    check_decision_source,
    check_required_artifacts,
    check_proposal,
    check_specs,
    check_design,
    check_tasks,
    check_traceability,
    check_glossary_coverage,
)


APPLY_CHECKS = (
    *BUNDLE_CHECKS,
    check_all_tasks_done,
    check_completed_paths_exist,
    check_evidence,
)


COMPLETION_CHECKS = (
    *APPLY_CHECKS,
    check_semantic_evidence,
    check_supervised_behavioral_evidence,
    check_delta_sync_state,
)


def _artifact_for_path(raw: str) -> str | None:
    path = Path(raw)
    if path.name == 'proposal.md':
        return 'proposal'
    if path.name == 'design.md':
        return 'design'
    if path.name == 'tasks.md':
        return 'tasks'
    if path.name == 'spec.md' and 'specs' in path.parts:
        return 'specs'
    return None


def resolve_targets(raw_targets: list[str]) -> tuple[list[Path], list[str]]:
    resolved: dict[str, Path] = {}
    unresolved: list[str] = []
    for raw in raw_targets:
        candidate = Path(raw)
        absolute = (
            candidate.resolve()
            if candidate.is_absolute()
            else (handoff_config.REPO_ROOT / candidate).resolve()
        )
        change_dir: Path | None = None
        if (
            absolute.is_dir()
            and absolute.parent == handoff_config.CHANGES_ROOT
        ):
            change_dir = absolute
        else:
            try:
                relative = absolute.relative_to(handoff_config.CHANGES_ROOT)
            except ValueError:
                direct = handoff_config.CHANGES_ROOT / raw
                change_dir = direct if direct.is_dir() else None
            else:
                if relative.parts and relative.parts[0] not in NON_CHANGE_DIRS:
                    possible = handoff_config.CHANGES_ROOT / relative.parts[0]
                    change_dir = possible if possible.is_dir() else None
        if change_dir is None:
            unresolved.append(raw)
        else:
            resolved[change_dir.name] = change_dir
    return [resolved[name] for name in sorted(resolved)], unresolved


def discover_all_changes() -> list[Path]:
    if not handoff_config.CHANGES_ROOT.is_dir():
        return []
    return sorted(
        path
        for path in handoff_config.CHANGES_ROOT.iterdir()
        if path.is_dir() and path.name not in NON_CHANGE_DIRS
    )


def run_checks(
    change_dir: Path, mode: str, artifact: str | None = None
) -> list[Finding]:
    docs = load_change(change_dir)
    if mode == 'artifact':
        if artifact is None:
            raise ValueError('artifact mode requires an artifact identifier')
        checks = ARTIFACT_CHECKS[artifact]
        findings = [item for check in checks for item in check(docs)]
        findings.extend(check_placeholders(docs, artifact))
        return deduplicate(findings)
    checks = (
        BUNDLE_CHECKS
        if mode == 'bundle'
        else APPLY_CHECKS
        if mode == 'apply'
        else COMPLETION_CHECKS
    )
    findings = [item for check in checks for item in check(docs)]
    findings.extend(check_placeholders(docs))
    return deduplicate(findings)


def _config_findings(change: str) -> list[Finding]:
    return [
        Finding(
            ERROR, change, 'openspec/handoff.json', 'config-invalid', message
        )
        for message in handoff_config.config_errors()
    ]


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description='Validate deterministic OpenSpec handoff readiness.'
    )
    parser.add_argument('targets', nargs='*')
    parser.add_argument(
        '--mode',
        choices=('artifact', 'bundle', 'apply', 'completion'),
        default='bundle',
    )
    parser.add_argument('--artifact', choices=tuple(ARTIFACT_CHECKS))
    parser.add_argument('--all', action='store_true')
    parser.add_argument('--no-exempt', action='store_true')
    parser.add_argument('--json', action='store_true')
    return parser.parse_args(argv)


def _select_change_dirs(args: argparse.Namespace) -> list[Path]:
    if args.all and args.targets:
        raise ValueError('--all cannot be combined with explicit targets')
    change_dirs, unresolved = (
        (discover_all_changes(), [])
        if args.all
        else resolve_targets(args.targets)
    )
    if not args.all and not args.targets:
        raise ValueError('provide a change target or --all')
    if unresolved:
        raise ValueError(
            'unresolved OpenSpec target(s): ' + ', '.join(unresolved)
        )
    return change_dirs


def _infer_artifacts_by_change(targets: list[str]) -> dict[str, set[str]]:
    inferred_artifacts: dict[str, set[str]] = {}
    for raw in targets:
        kind = _artifact_for_path(raw)
        if kind is None:
            continue
        raw_path = Path(raw)
        absolute = (
            raw_path.resolve()
            if raw_path.is_absolute()
            else (handoff_config.REPO_ROOT / raw_path).resolve()
        )
        try:
            name = absolute.relative_to(handoff_config.CHANGES_ROOT).parts[0]
        except (ValueError, IndexError):
            continue
        inferred_artifacts.setdefault(name, set()).add(kind)
    return inferred_artifacts


def _artifact_selection(
    args: argparse.Namespace, change_dirs: list[Path]
) -> dict[str, set[str]]:
    if args.mode != 'artifact':
        return {}
    if args.artifact:
        return {path.name: {args.artifact} for path in change_dirs}
    inferred = _infer_artifacts_by_change(args.targets)
    if any(change_dir.name not in inferred for change_dir in change_dirs):
        raise ValueError(
            'artifact mode requires --artifact for a change name, or '
            'inferable artifact file paths'
        )
    return inferred


def _evaluate_change(
    change_dir: Path, mode: str, artifact_ids: set[str]
) -> list[Finding]:
    findings = _config_findings(change_dir.name)
    if mode != 'artifact':
        findings.extend(run_checks(change_dir, mode))
        return findings
    for artifact_id in sorted(artifact_ids):
        findings.extend(run_checks(change_dir, mode, artifact_id))
    return findings


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        change_dirs = _select_change_dirs(args)
        artifacts_by_change = _artifact_selection(args, change_dirs)
    except ValueError as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2

    results: dict[str, list[Finding]] = {}
    exemptions: dict[str, str] = {}
    failed = False
    for change_dir in change_dirs:
        docs = load_change(change_dir)
        findings = _evaluate_change(
            change_dir,
            args.mode,
            artifacts_by_change.get(docs.name, set()),
        )
        results[docs.name] = findings
        reason = (
            docs.exempt_reason
            if args.mode not in {'apply', 'completion'}
            else None
        )
        if reason and not args.no_exempt:
            exemptions[docs.name] = reason
        elif any(item.level == ERROR for item in findings):
            failed = True

    payload = {
        'mode': args.mode,
        'artifact': args.artifact,
        'exemptions': exemptions,
        'findings': [
            item.__dict__ for findings in results.values() for item in findings
        ],
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        for change, findings in results.items():
            errors = [item for item in findings if item.level == ERROR]
            status = (
                'EXEMPT'
                if change in exemptions
                else 'FAIL'
                if errors
                else 'OK'
            )
            print(f'{status} {change} [{args.mode}]')
            if change in exemptions:
                print(f'  exemption: {exemptions[change]}')
            for item in findings:
                print(
                    f'  {item.level} {item.location} [{item.code}] {item.message}'
                )
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
