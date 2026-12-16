"""Semantic verification report of a change.

A completed change carries ``evidence/verification-report.json``: bound to
the change, to the digest of its decision source and to the current
repository fingerprint, mapping every requirement, scenario and design
decision to resolvable implementation and test evidence, with no blocker
and a ``passed`` verdict.
"""

from __future__ import annotations

import json
import re

from harness import handoff_config, handoff_repository
from harness.handoff_decision_titles import normalize_mapping_items
from harness.handoff_documents import (
    ChangeDocs,
    Finding,
    decision_blocks,
    deduplicate,
    finding,
    parse_requirements,
    read_text,
)


def _semantic(docs: ChangeDocs, code: str, message: str) -> Finding:
    """A finding located at the change's semantic verification report."""
    return finding(docs, handoff_config.SEMANTIC_EVIDENCE_PATH, code, message)


def _decision_source_digest(docs: ChangeDocs) -> str | None:
    manifest = read_text(docs.root / '.openspec.yaml')
    match = re.search(
        r'^\s+sha256:\s*([0-9a-f]{64})\s*$', manifest, re.I | re.M
    )
    return match.group(1).lower() if match else None


def _evidence_path_resolves(entry: object) -> bool:
    """Resolve a citation and, when present, verify its semantic anchor.

    The optional ``path:line#symbol`` suffix keeps existing file-only and
    line-only reports readable while allowing new reports to prove that the
    cited line names the implementation or test being claimed.
    """
    if not isinstance(entry, str) or not entry.strip():
        return False
    reference = entry.strip()
    line: int | None = None
    anchor: str | None = None
    match = re.fullmatch(
        r'(?P<path>.+?):(?P<line>\d+)'
        r'(?:#(?P<anchor>[A-Za-z_][A-Za-z0-9_]*))?',
        reference,
    )
    if match:
        reference = match.group('path')
        line = int(match.group('line'))
        anchor = match.group('anchor')
    candidate = (handoff_config.REPO_ROOT / reference).resolve()
    try:
        candidate.relative_to(handoff_config.REPO_ROOT.resolve())
    except ValueError:
        return False
    if line is None:
        return candidate.is_file()
    if not candidate.is_file():
        return False
    lines = read_text(candidate).splitlines()
    if not 0 < line <= len(lines):
        return False
    return (
        anchor is None
        or re.search(rf'\b{re.escape(anchor)}\b', lines[line - 1]) is not None
    )


def _evidence_list_resolves(value: object) -> bool:
    return (
        isinstance(value, list)
        and bool(value)
        and all(_evidence_path_resolves(entry) for entry in value)
    )


def _mapping_is_covered(item: object) -> bool:
    if not isinstance(item, dict):
        return False
    status = str(item.get('status', '')).lower()
    evidence = item.get('evidence', [])
    implementation = item.get('implementationEvidence', evidence)
    tests = item.get('testEvidence', evidence)
    return (
        status in {'covered', 'followed', 'passed'}
        and _evidence_list_resolves(implementation)
        and _evidence_list_resolves(tests)
    )


def _semantic_report_metadata_findings(
    docs: ChangeDocs, report: dict[str, object]
) -> list[Finding]:
    required_fields = (
        'schemaVersion',
        'artifactType',
        'changeName',
        'sourceDigest',
        'repositoryFingerprint',
        'requirements',
        'scenarios',
        'designDecisions',
        'blockers',
        'warnings',
        'verdict',
    )
    missing = [field for field in required_fields if field not in report]
    if missing:
        return [
            _semantic(
                docs,
                'semantic-report-shape',
                'Missing semantic report fields: ' + ', '.join(missing) + '.',
            )
        ]
    findings: list[Finding] = []
    if report.get('schemaVersion') != '1.0.0':
        findings.append(
            _semantic(
                docs,
                'semantic-report-shape',
                'Unsupported semantic report schemaVersion.',
            )
        )
    if report.get('artifactType') != 'verification-report':
        findings.append(
            _semantic(
                docs,
                'semantic-report-shape',
                'Semantic report artifactType must be verification-report.',
            )
        )
    if report.get('changeName') != docs.name:
        findings.append(
            _semantic(
                docs,
                'semantic-report-change',
                'Semantic report is bound to a different change.',
            )
        )
    expected_digest = _decision_source_digest(docs)
    source_digest = report.get('sourceDigest')
    if not isinstance(source_digest, str) or (
        expected_digest is not None
        and source_digest.lower() != expected_digest
    ):
        findings.append(
            _semantic(
                docs,
                'semantic-report-source',
                'Semantic report sourceDigest does not match .openspec.yaml.',
            )
        )
    recorded = report.get('repositoryFingerprint')
    if not isinstance(recorded, dict):
        findings.append(
            _semantic(
                docs,
                'semantic-report-fingerprint',
                'repositoryFingerprint must be an object.',
            )
        )
    else:
        try:
            current = handoff_repository.current_repository_fingerprint(
                exclude_paths=handoff_repository.evidence_exclusions()
            )
        except ValueError as exc:
            findings.append(
                _semantic(
                    docs,
                    'semantic-report-fingerprint',
                    str(exc),
                )
            )
        else:
            if recorded != current:
                findings.append(
                    _semantic(
                        docs,
                        'semantic-report-stale',
                        'repositoryFingerprint does not match current state.',
                    )
                )
    return findings


def _semantic_mapping_findings(
    docs: ChangeDocs,
    expected_names: set[str],
    report_items: object,
    key: str,
    missing_code: str,
    incomplete_code: str,
    subject: str,
) -> list[Finding]:
    items = normalize_mapping_items(docs.design, report_items, key)
    names = {str(item.get(key)) for item in items}
    findings = [
        _semantic(
            docs,
            missing_code,
            f'{subject} is not mapped: {name}.',
        )
        for name in sorted(expected_names - names)
    ]
    findings.extend(
        _semantic(
            docs,
            incomplete_code,
            f'{subject} mapping is incomplete: {item.get(key)}.',
        )
        for item in items
        if str(item.get(key)) in expected_names
        and not _mapping_is_covered(item)
    )
    return findings


def _semantic_terminal_findings(
    docs: ChangeDocs, report: dict[str, object]
) -> list[Finding]:
    findings: list[Finding] = []
    blockers = report.get('blockers')
    if not isinstance(blockers, list):
        findings.append(
            _semantic(
                docs,
                'semantic-report-shape',
                'blockers must be a list.',
            )
        )
    elif blockers:
        findings.append(
            _semantic(
                docs,
                'semantic-blocker',
                f'Semantic report contains {len(blockers)} blocker(s).',
            )
        )
    warnings = report.get('warnings')
    if not isinstance(warnings, list):
        findings.append(
            _semantic(
                docs,
                'semantic-report-shape',
                'warnings must be a list.',
            )
        )
    else:
        findings.extend(
            _semantic(
                docs,
                'semantic-warning-scope',
                'Warnings may only classify out-of-contract improvements.',
            )
            for warning in warnings
            if not isinstance(warning, dict)
            or warning.get('classification') != 'out-of-contract'
        )
    if report.get('verdict') != 'passed':
        findings.append(
            _semantic(
                docs,
                'semantic-verdict-blocked',
                'Semantic report terminal verdict is not passed.',
            )
        )
    return findings


def check_semantic_evidence(docs: ChangeDocs) -> list[Finding]:
    """Require a current, source-bound semantic verification report."""
    try:
        docs.root.resolve().relative_to(handoff_config.CHANGES_ROOT.resolve())
    except ValueError:
        return []
    report_path = docs.root / handoff_config.SEMANTIC_EVIDENCE_PATH
    if not report_path.is_file():
        return [
            _semantic(
                docs,
                'semantic-report-missing',
                'Structured semantic verification report is missing.',
            )
        ]
    try:
        report = json.loads(report_path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError) as exc:
        return [
            _semantic(
                docs,
                'semantic-report-invalid',
                f'Cannot read semantic verification report: {exc}.',
            )
        ]
    if not isinstance(report, dict):
        return [
            _semantic(
                docs,
                'semantic-report-invalid',
                'Semantic verification report must be a JSON object.',
            )
        ]
    findings = _semantic_report_metadata_findings(docs, report)
    if any(item.code == 'semantic-report-shape' for item in findings):
        return deduplicate(findings)
    requirements = parse_requirements(docs)
    findings.extend(
        _semantic_mapping_findings(
            docs,
            {item.name for item in requirements},
            report.get('requirements'),
            'requirement',
            'semantic-requirement-unmapped',
            'semantic-requirement-blocker',
            'Requirement',
        )
    )
    findings.extend(
        _semantic_mapping_findings(
            docs,
            {
                scenario.name
                for requirement in requirements
                for scenario in requirement.scenarios
            },
            report.get('scenarios'),
            'scenario',
            'semantic-scenario-unmapped',
            'semantic-scenario-blocker',
            'Scenario',
        )
    )
    findings.extend(
        _semantic_mapping_findings(
            docs,
            {name for name, _, _ in decision_blocks(docs.design)},
            report.get('designDecisions'),
            'decision',
            'semantic-design-unmapped',
            'semantic-design-blocker',
            'Design decision',
        )
    )
    findings.extend(_semantic_terminal_findings(docs, report))
    return deduplicate(findings)
