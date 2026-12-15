"""Gate evidence: the hook contract, the state fingerprint and verification.

A change or review session is complete only when a current, structured
report proves every blocking gate passed against the working tree as it
stands. The gate contract is read from the repository's
``.pre-commit-config.yaml``; a report claiming a different blocking level is
rejected. The report carries a working-tree fingerprint, so evidence stops
being valid the moment the code changes.

Every function takes the repository root or the hook configuration it
reads, so a projected verifier passes the paths of the repository it
operates on. The verify path runs under interpreters the harness does not
control, so nothing here may import a third-party package.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

EVIDENCE_SCHEMA_VERSION = '1.0.0'
EVIDENCE_ARTIFACT_TYPE = 'gate-report'
EFFECTIVE_PROFILE = 'harness'

EVIDENCE_PATH_RE = re.compile(
    r'^(?:openspec/changes|\.agents/sessions)/[^/]+/evidence/gate-report\.json$'
)
EVIDENCE_REPORT_RE = re.compile(
    r'^openspec/changes/[^/]+/evidence/'
    r'(?:gate-report|verification-report)\.json$|'
    r'^\.agents/sessions/[^/]+/evidence/gate-report\.json$'
)
# Parse the hook roster without third-party dependencies; aliases name gates.
HOOK_ID_RE = re.compile(r'^\s*(?:-\s+id|alias):\s*([A-Za-z0-9._-]+)\s*$')


class EvidenceError(Exception):
    """The evidence cannot be trusted, with the reason as the message."""


def git_output(root: Path, args: list[str]) -> str:
    completed = subprocess.run(
        ['git', *args],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        raise EvidenceError(f'git {" ".join(args)} failed')
    return completed.stdout


def git_head(root: Path) -> str:
    head = git_output(root, ['rev-parse', 'HEAD']).strip()
    if not head:
        raise EvidenceError('unable to resolve git HEAD')
    return head


def stage_hooks(config: Path, stage: str) -> set[str]:
    """Hook ids the configuration declares for ``stage``."""
    pattern = re.compile(rf'^\s*stages:\s*\[[^\]]*{stage}')
    hooks: set[str] = set()
    current = ''
    for line in config.read_text(encoding='utf-8').splitlines():
        match = HOOK_ID_RE.match(line)
        if match:
            current = match.group(1)
        elif pattern.match(line):
            hooks.add(current)
    return hooks


def hook_contract(config: Path) -> dict[str, bool]:
    if not config.is_file():
        raise EvidenceError('.pre-commit-config.yaml is missing')
    contract: dict[str, bool] = {}
    for line in config.read_text(encoding='utf-8').splitlines():
        match = HOOK_ID_RE.match(line)
        if match:
            contract[match.group(1)] = True
    if not contract:
        raise EvidenceError('.pre-commit-config.yaml declares no gate')
    return contract


def normalize_repo_path(root: Path, raw_path: str) -> str:
    path = Path(raw_path)
    if path.is_absolute():
        path = path.resolve().relative_to(root)
    normalized = path.as_posix()
    return normalized[2:] if normalized.startswith('./') else normalized


def resolve_evidence_path(root: Path, raw_path: str) -> tuple[Path, str]:
    candidate = Path(raw_path)
    requested = candidate if candidate.is_absolute() else root / candidate
    resolved = requested.resolve()
    try:
        relative = resolved.relative_to(root).as_posix()
    except ValueError as exc:
        raise EvidenceError(
            'evidence path must stay inside the repository'
        ) from exc
    if Path(os.path.abspath(requested)) != resolved:
        raise EvidenceError('evidence path must not redirect through symlinks')
    if not EVIDENCE_PATH_RE.match(relative):
        raise EvidenceError(
            'evidence path must be '
            'openspec/changes/<name>/evidence/gate-report.json or '
            '.agents/sessions/<review>/evidence/gate-report.json'
        )
    return resolved, relative


def detect_changed_files(root: Path) -> list[str]:
    changed: set[str] = set()
    for args in (
        ['diff', '--name-only', '--cached'],
        ['diff', '--name-only'],
        ['ls-files', '--others', '--exclude-standard'],
    ):
        changed |= {
            normalize_repo_path(root, line)
            for line in git_output(root, args).splitlines()
            if line.strip()
        }
    return sorted(changed)


def _path_state(root: Path, repo_path: str) -> dict[str, str]:
    path = root / repo_path
    if path.is_symlink():
        digest = hashlib.sha256(os.readlink(path).encode('utf-8')).hexdigest()
        return {'path': repo_path, 'kind': 'symlink', 'sha256': digest}
    if path.is_file():
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        return {'path': repo_path, 'kind': 'file', 'sha256': digest}
    kind = 'other' if path.exists() else 'missing'
    return {'path': repo_path, 'kind': kind, 'sha256': ''}


def evidence_excluded_paths(
    root: Path, evidence_relative_path: str
) -> list[str]:
    excluded = {normalize_repo_path(root, evidence_relative_path)}
    changes_root = root / 'openspec' / 'changes'
    if changes_root.is_dir():
        for change_dir in sorted(changes_root.iterdir()):
            if change_dir.is_dir() and change_dir.name != 'archive':
                prefix = f'openspec/changes/{change_dir.name}/evidence'
                excluded.add(f'{prefix}/gate-report.json')
                excluded.add(f'{prefix}/verification-report.json')
    return sorted(excluded)


def _normalized_exit_code(gate: dict[str, Any]) -> int:
    value = gate.get('exitCode')
    if isinstance(value, int):
        return value
    return 0 if gate.get('status') == 'passed' else -1


def _fingerprint_payload(
    root: Path,
    *,
    changed_files: list[str],
    gates: list[dict[str, Any]],
    excluded_paths: list[str],
) -> dict[str, Any]:
    tracked = sorted(
        {
            normalize_repo_path(root, item)
            for item in changed_files
            if normalize_repo_path(root, item) not in excluded_paths
        }
    )
    return {
        'head': git_head(root),
        'files': [_path_state(root, item) for item in tracked],
        'effectiveProfile': EFFECTIVE_PROFILE,
        'gateContract': [
            {
                'name': str(gate.get('gateId', '')),
                'command': str(gate.get('command', '')),
                'blocking': bool(gate.get('blocking', True)),
                'status': str(gate.get('status', '')),
                'exitCode': _normalized_exit_code(gate),
            }
            for gate in gates
        ],
        'excludedPaths': sorted(excluded_paths),
    }


def state_fingerprint(
    root: Path,
    *,
    changed_files: list[str],
    gates: list[dict[str, Any]],
    excluded_paths: list[str],
) -> dict[str, Any]:
    payload = _fingerprint_payload(
        root,
        changed_files=changed_files,
        gates=gates,
        excluded_paths=excluded_paths,
    )
    encoded = json.dumps(
        payload, ensure_ascii=True, sort_keys=True, separators=(',', ':')
    ).encode('utf-8')
    return {
        'algorithm': 'sha256',
        'value': hashlib.sha256(encoded).hexdigest(),
        'head': payload['head'],
        'excludedPaths': payload['excludedPaths'],
    }


def require_shape(report: object) -> dict[str, Any]:
    if not isinstance(report, dict):
        raise EvidenceError('evidence root must be a JSON object')
    if report.get('schemaVersion') != EVIDENCE_SCHEMA_VERSION:
        raise EvidenceError('unsupported evidence schemaVersion')
    if report.get('artifactType') != EVIDENCE_ARTIFACT_TYPE:
        raise EvidenceError('invalid evidence artifactType')
    if report.get('status') != 'completed':
        raise EvidenceError('evidence lifecycle status is not completed')
    if report.get('resultStatus') != 'passed':
        raise EvidenceError('resultStatus is not passed')
    for field in ('reviewId', 'createdAt', 'updatedAt', 'effectiveProfile'):
        value = report.get(field)
        if not isinstance(value, str) or not value:
            raise EvidenceError(f'evidence field {field} is missing')
    if not isinstance(report.get('stateFingerprint'), dict):
        raise EvidenceError('stateFingerprint is missing')
    files = report.get('changedFiles')
    if not isinstance(files, list) or not all(
        isinstance(item, str) for item in files
    ):
        raise EvidenceError('changedFiles must be a list of paths')
    return report


def require_gates(report: dict[str, Any]) -> list[dict[str, Any]]:
    gates = report.get('gates')
    if (
        not isinstance(gates, list)
        or not gates
        or not all(isinstance(gate, dict) for gate in gates)
    ):
        raise EvidenceError('evidence contains no gates')
    blocking = [gate for gate in gates if gate.get('blocking') is True]
    if not blocking:
        raise EvidenceError('evidence contains no blocking gate')
    if any(
        gate.get('status') != 'passed' or gate.get('exitCode') != 0
        for gate in blocking
    ):
        raise EvidenceError('every blocking gate must pass with exitCode 0')
    return gates


def require_contract(config: Path, gates: list[dict[str, Any]]) -> None:
    """The repository decides what blocks, never the report."""
    contract = hook_contract(config)
    recorded = {str(gate.get('gateId')) for gate in gates}
    missing = sorted(set(contract) - recorded)
    if missing:
        raise EvidenceError(
            'evidence omits declared gates: ' + ', '.join(missing)
        )
    demoted = sorted(
        str(gate.get('gateId'))
        for gate in gates
        if str(gate.get('gateId')) in contract
        and bool(gate.get('blocking')) != contract[str(gate.get('gateId'))]
    )
    if demoted:
        raise EvidenceError(
            'gate blocking level diverges from the contract: '
            + ', '.join(demoted)
        )


def require_freshness(
    root: Path,
    report: dict[str, Any],
    gates: list[dict[str, Any]],
    relative_path: str,
) -> None:
    recorded = report['stateFingerprint']
    excluded = recorded.get('excludedPaths')
    if not isinstance(excluded, list) or not all(
        isinstance(item, str) for item in excluded
    ):
        raise EvidenceError('stateFingerprint.excludedPaths is missing')
    if not all(EVIDENCE_REPORT_RE.match(item) for item in excluded):
        raise EvidenceError(
            'excludedPaths may only hold derived evidence reports'
        )
    if normalize_repo_path(root, relative_path) not in excluded:
        raise EvidenceError(
            'stateFingerprint does not exclude its own evidence'
        )
    observed = [
        item
        for item in detect_changed_files(root)
        if item not in set(excluded)
    ]
    if sorted(report['changedFiles']) != sorted(observed):
        raise EvidenceError('changedFiles does not match the repository state')
    current = state_fingerprint(
        root,
        changed_files=report['changedFiles'],
        gates=gates,
        excluded_paths=excluded,
    )
    if recorded != current:
        raise EvidenceError(
            'state fingerprint does not match current repository state'
        )


def verify_evidence(root: Path, config: Path, raw_path: str) -> str:
    """Re-check one stored report against the repository as it stands."""
    evidence_path, relative_path = resolve_evidence_path(root, raw_path)
    try:
        report = json.loads(evidence_path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError) as exc:
        raise EvidenceError(str(exc)) from exc
    report = require_shape(report)
    gates = require_gates(report)
    require_contract(config, gates)
    require_freshness(root, report, gates, relative_path)
    return 'evidence is current and every blocking gate passed'
