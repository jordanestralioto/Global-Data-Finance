"""Bundle checks of the proposal, the delta specs and the change manifest.

The proposal must state why, what, the non-goals and a concrete impact; each
delta requirement must be normative with happy, negative and boundary
scenarios, each holding its own WHEN and THEN. Active changes also bind to
the shared decision-source provenance validation.
"""

from __future__ import annotations

import re

from harness import handoff_config
from harness.decision_provenance import validate_decision_source
from harness.handoff_documents import (
    ChangeDocs,
    Finding,
    cited_paths,
    finding,
    parse_requirements,
    read_text,
    section_body,
    strip_fences,
)

PLACEHOLDER_RE = re.compile(
    r'\b(?:TBD|TODO|FIXME|XXX)\b|\?\?\?|<preencher>|<placeholder>|'
    r'\ba definir\b|\bdecidir depois\b|\bto be (?:defined|decided)\b|'
    r'\bdecide during implementation\b',
    re.I,
)


def check_schema(docs: ChangeDocs) -> list[Finding]:
    schema_file = docs.root / '.openspec.yaml'
    text = read_text(schema_file) or read_text(
        handoff_config.REPO_ROOT / 'openspec' / 'config.yaml'
    )
    match = re.search(r'^schema:\s*([^\s#]+)', text, re.M)
    schema = match.group(1) if match else ''
    if schema == handoff_config.SUPPORTED_SCHEMA:
        return []
    return [
        finding(
            docs,
            '.openspec.yaml',
            'unsupported-schema',
            f'Expected schema {handoff_config.SUPPORTED_SCHEMA!r}; found {schema or "none"!r}.',
        )
    ]


def check_decision_source(docs: ChangeDocs) -> list[Finding]:
    """Bind active changes to shared decision-source provenance validation."""
    try:
        docs.root.resolve().relative_to(handoff_config.CHANGES_ROOT.resolve())
    except ValueError:
        # Artifact-isolated fixtures have no active ownership registry.
        return []
    try:
        _, findings = validate_decision_source(
            handoff_config.REPO_ROOT, docs.root
        )
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        return [
            finding(
                docs,
                '.openspec.yaml',
                'decision-preflight-failed',
                str(exc),
            )
        ]
    return [
        finding(docs, '.openspec.yaml', item['code'], item['message'])
        for item in findings
    ]


def check_required_artifacts(docs: ChangeDocs) -> list[Finding]:
    findings = [
        finding(docs, name, 'artifact-missing', f'{name} is missing or empty.')
        for name, value in (
            ('proposal.md', docs.proposal),
            ('design.md', docs.design),
            ('tasks.md', docs.tasks),
        )
        if not value.strip()
    ]
    if not docs.specs:
        findings.append(
            finding(
                docs,
                'specs/',
                'artifact-missing',
                'No delta spec exists at specs/<capability>/spec.md.',
            )
        )
    return findings


def check_placeholders(
    docs: ChangeDocs, artifact: str | None = None
) -> list[Finding]:
    targets: dict[str, str] = {}
    if artifact in (None, 'proposal'):
        targets['proposal.md'] = docs.proposal
    if artifact in (None, 'design'):
        targets['design.md'] = docs.design
    if artifact in (None, 'tasks'):
        targets['tasks.md'] = docs.tasks
    if artifact in (None, 'specs'):
        targets.update(
            (str(path.relative_to(docs.root)), text)
            for path, text in docs.specs.items()
        )
    findings: list[Finding] = []
    for location, text in targets.items():
        for number, line in enumerate(strip_fences(text).splitlines(), 1):
            if match := PLACEHOLDER_RE.search(line):
                findings.append(
                    finding(
                        docs,
                        f'{location}:{number}',
                        'placeholder',
                        f'Unresolved placeholder {match.group(0)!r}.',
                    )
                )
    return findings


def check_proposal(docs: ChangeDocs) -> list[Finding]:
    if not docs.proposal.strip():
        return [
            finding(
                docs,
                'proposal.md',
                'artifact-missing',
                'proposal.md is missing or empty.',
            )
        ]
    findings: list[Finding] = []
    sections = {
        'Why': re.compile(r'^##\s+Why\s*$', re.I),
        'What Changes': re.compile(r'^##\s+What Changes\s*$', re.I),
        'Non-Goals': re.compile(r'^##\s+Non-Goals\s*$', re.I),
        'Impact': re.compile(r'^##\s+Impact\s*$', re.I),
    }
    for label, pattern in sections.items():
        body = section_body(docs.proposal, pattern)
        if body is None or not body.strip():
            findings.append(
                finding(
                    docs,
                    'proposal.md',
                    'proposal-section-empty',
                    f'Section "## {label}" is missing or empty.',
                )
            )
    impact = section_body(docs.proposal, sections['Impact']) or ''
    if not cited_paths(impact):
        findings.append(
            finding(
                docs,
                'proposal.md',
                'impact-no-path',
                'Impact must cite at least one concrete repository path.',
            )
        )
    return findings


def check_specs(docs: ChangeDocs) -> list[Finding]:
    if not docs.specs:
        return [
            finding(
                docs, 'specs/', 'artifact-missing', 'No delta spec exists.'
            )
        ]
    findings: list[Finding] = []
    requirements = parse_requirements(docs)
    if not requirements:
        return [
            finding(
                docs,
                'specs/',
                'spec-empty',
                'No "### Requirement:" was found.',
            )
        ]
    required_kinds = {'happy', 'negative', 'boundary'}
    for requirement in requirements:
        location = requirement.at()
        if not re.search(r'\b(?:SHALL|MUST)\b', requirement.name):
            findings.append(
                finding(
                    docs,
                    location,
                    'requirement-not-normative',
                    f'Requirement heading {requirement.name!r} must use SHALL or MUST.',
                )
            )
        if not requirement.scenarios:
            findings.append(
                finding(
                    docs,
                    location,
                    'scenario-missing',
                    f'Requirement {requirement.name!r} has no scenario.',
                )
            )
        present_kinds: set[str] = set()
        for scenario in requirement.scenarios:
            if not scenario.kind:
                findings.append(
                    finding(
                        docs,
                        requirement.at(scenario.line),
                        'scenario-kind-missing',
                        f'Scenario {scenario.name!r} must start with [happy], [negative], or [boundary].',
                    )
                )
            else:
                present_kinds.add(scenario.kind)
            upper = scenario.body.upper()
            if 'WHEN' not in upper or 'THEN' not in upper:
                findings.append(
                    finding(
                        docs,
                        requirement.at(scenario.line),
                        'scenario-not-testable',
                        f'Scenario {scenario.name!r} must contain its own WHEN and THEN.',
                    )
                )
        missing = required_kinds - present_kinds - set(requirement.na_kinds)
        findings.extend(
            finding(
                docs,
                location,
                'scenario-class-missing',
                f'Requirement {requirement.name!r} lacks [{kind}] coverage or a structured N/A rationale.',
            )
            for kind in sorted(missing)
        )
    return findings
