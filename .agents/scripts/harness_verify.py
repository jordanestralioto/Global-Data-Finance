"""Produce and re-verify change or review-session gate evidence.

A change is complete only when a current, structured report proves every
blocking gate passed against the working tree as it stands. This command
runs every gate declared in `.pre-commit-config.yaml` and writes that
report, or re-checks one already written; the contract, the fingerprint
and the verification rules live in `harness/gate_evidence.py`.

The verify path runs under interpreters this repository does not control,
so nothing here may import a third-party package.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from harness import gate_evidence
from harness.gate_evidence import (
    EFFECTIVE_PROFILE,
    EVIDENCE_ARTIFACT_TYPE,
    EVIDENCE_SCHEMA_VERSION,
    EvidenceError,
)
from harness.paths import repo_root

REPO_ROOT = repo_root()
PRECOMMIT_CONFIG = REPO_ROOT / '.pre-commit-config.yaml'
COMMIT_MSG_SAMPLE = 'feat(harness): synthetic commit-msg gate evidence\n'


def commit_msg_hooks() -> set[str]:
    """Hook ids declared for the commit-msg stage."""
    return gate_evidence.stage_hooks(PRECOMMIT_CONFIG, 'commit-msg')


def pre_push_hooks() -> set[str]:
    """Hook ids declared for the pre-push stage."""
    return gate_evidence.stage_hooks(PRECOMMIT_CONFIG, 'pre-push')


def manual_hooks() -> set[str]:
    """Hook ids declared for the manual stage."""
    return gate_evidence.stage_hooks(PRECOMMIT_CONFIG, 'manual')


def hook_contract() -> dict[str, bool]:
    """Every gate this repository declares, keyed by its blocking level."""
    return gate_evidence.hook_contract(PRECOMMIT_CONFIG)


def resolve_evidence_path(raw_path: str) -> tuple[Path, str]:
    return gate_evidence.resolve_evidence_path(REPO_ROOT, raw_path)


def verify_evidence(raw_path: str) -> str:
    return gate_evidence.verify_evidence(REPO_ROOT, PRECOMMIT_CONFIG, raw_path)


def run_gate(hook_id: str) -> dict[str, Any]:
    extra: list[str] = []
    message: Path | None = None
    if hook_id in commit_msg_hooks():
        with NamedTemporaryFile('w', encoding='utf-8', delete=False) as handle:
            handle.write(COMMIT_MSG_SAMPLE)
        message = Path(handle.name)
        extra = [
            '--hook-stage',
            'commit-msg',
            '--commit-msg-filename',
            str(message),
        ]
    elif hook_id in pre_push_hooks():
        extra = ['--hook-stage', 'pre-push']
    elif hook_id in manual_hooks():
        extra = ['--hook-stage', 'manual']
    command = ' '.join(['pre-commit', 'run', '--all-files', *extra, hook_id])
    started, start = datetime.now(UTC), time.monotonic()
    try:
        completed = subprocess.run(
            ['pre-commit', 'run', '--all-files', *extra, hook_id],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
    finally:
        if message is not None:
            message.unlink(missing_ok=True)
    duration, finished = time.monotonic() - start, datetime.now(UTC)
    passed = completed.returncode == 0
    streams = (completed.stdout, completed.stderr)
    output = '\n'.join(filter(None, streams)).strip()
    return {
        'gateId': hook_id,
        'label': hook_id,
        'command': command,
        'blocking': True,
        'status': 'passed' if passed else 'failed',
        'classification': 'code',
        'startedAt': started.isoformat(),
        'finishedAt': finished.isoformat(),
        'durationSeconds': round(duration, 3),
        'exitCode': completed.returncode,
        'outcome': output or ('passed' if passed else 'failed'),
    }


def build_report(
    gates: list[dict[str, Any]], evidence_relative_path: str
) -> dict[str, Any]:
    excluded = gate_evidence.evidence_excluded_paths(
        REPO_ROOT, evidence_relative_path
    )
    changed_files = [
        item
        for item in gate_evidence.detect_changed_files(REPO_ROOT)
        if item not in set(excluded)
    ]
    now = datetime.now(UTC).isoformat()
    evidence_owner = Path(evidence_relative_path).parts[2]
    blocking_failed = any(
        gate['blocking'] and gate['status'] != 'passed' for gate in gates
    )
    return {
        'artifactType': EVIDENCE_ARTIFACT_TYPE,
        'schemaVersion': EVIDENCE_SCHEMA_VERSION,
        'reviewId': f'{evidence_owner}-{gate_evidence.git_head(REPO_ROOT)[:12]}',
        'status': 'completed',
        'resultStatus': 'failed' if blocking_failed else 'passed',
        'createdAt': now,
        'updatedAt': now,
        'effectiveProfile': EFFECTIVE_PROFILE,
        'changedFiles': changed_files,
        'gates': gates,
        'stateFingerprint': gate_evidence.state_fingerprint(
            REPO_ROOT,
            changed_files=changed_files,
            gates=gates,
            excluded_paths=excluded,
        ),
    }


def _run_gates(relative_path: str) -> tuple[bool, str]:
    contract = hook_contract()
    gates = [run_gate(hook_id) for hook_id in contract]
    evidence_path = REPO_ROOT / relative_path
    report = build_report(gates, relative_path)
    evidence_path.parent.mkdir(parents=True, exist_ok=True)
    evidence_path.write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + '\n',
        encoding='utf-8',
    )
    failed = [gate['gateId'] for gate in gates if gate['status'] != 'passed']
    if failed:
        return False, 'failing gates: ' + ', '.join(failed)
    return True, f'{len(gates)} gates passed'


def produce_evidence(raw_path: str) -> tuple[bool, str]:
    _, relative_path = resolve_evidence_path(raw_path)
    return _run_gates(relative_path)


def produce_precomposition_evidence(
    raw_path: str, plan_path_str: str, head_sha: str
) -> tuple[bool, str]:
    evidence_path, relative_path = resolve_evidence_path(raw_path)
    plan_path = REPO_ROOT / plan_path_str
    try:
        plan = json.loads(plan_path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise EvidenceError(f'publication plan unreadable: {exc}') from exc
    paths = plan.get('publicationPaths') if isinstance(plan, dict) else None
    if not isinstance(paths, list) or not all(
        isinstance(p, str) for p in paths
    ):
        raise EvidenceError('publicationPaths must be a list of paths')
    git_head_sha = gate_evidence.git_output(
        REPO_ROOT, ['rev-parse', 'HEAD']
    ).strip()
    if git_head_sha != head_sha:
        raise EvidenceError(
            f'HEAD {git_head_sha} != expected precomposition HEAD {head_sha}'
        )
    passed, message = _run_gates(relative_path)
    report = json.loads(evidence_path.read_text(encoding='utf-8'))
    pub_paths = sorted(paths)
    comp_digest = hashlib.sha256(
        ''.join(pub_paths).encode('utf-8')
    ).hexdigest()
    report['publication'] = {
        'precompositionHead': head_sha,
        'paths': pub_paths,
        'compositionDigest': f'sha256:{comp_digest}',
    }
    evidence_path.write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + '\n',
        encoding='utf-8',
    )
    return passed, message


def main() -> int:
    parser = argparse.ArgumentParser(
        description='Produce and verify change or review-session evidence.'
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        '--evidence-path', help='run every gate and write report'
    )
    group.add_argument('--verify-evidence', help='re-check an existing report')
    group.add_argument(
        '--precomposition-evidence-path', help='write precomposition report'
    )
    parser.add_argument('--publication-plan', help='cutover plan path')
    parser.add_argument('--precomposition-head', help='expected git HEAD sha')
    args = parser.parse_args()
    try:
        if args.verify_evidence:
            print(verify_evidence(args.verify_evidence))
            return 0
        if args.precomposition_evidence_path:
            if not args.publication_plan or not args.precomposition_head:
                raise EvidenceError(
                    '--publication-plan and --precomposition-head required with --precomposition-evidence-path'
                )
            passed, message = produce_precomposition_evidence(
                args.precomposition_evidence_path,
                args.publication_plan,
                args.precomposition_head,
            )
            print(message)
            return 0 if passed else 1
        passed, message = produce_evidence(args.evidence_path)
    except EvidenceError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(message)
    return 0 if passed else 1


if __name__ == '__main__':
    raise SystemExit(main())
