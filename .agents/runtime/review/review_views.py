"""Human-readable views of review artifacts.

An artifact becomes Markdown through one template of its type. This module
maps an artifact to that template and its context and substitutes the
context into a template file; locating the installed templates belongs to
the runtime.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from string import Template
from typing import Any

from review_contract import ArtifactError


def render_template_file(
    template_paths: Mapping[str, Path],
    template_name: str,
    context: dict[str, Any],
) -> str:
    template_path = template_paths.get(template_name)
    if template_path is None:
        raise ArtifactError(f'unknown template: {template_name}')
    if not template_path.exists():
        raise ArtifactError(f'missing template: {template_path}')
    raw = template_path.read_text(encoding='utf-8')
    safe_context = {
        key: stringify_template_value(value) for key, value in context.items()
    }
    return Template(raw).safe_substitute(safe_context).rstrip() + '\n'


def stringify_template_value(value: Any) -> str:
    if isinstance(value, list):
        return '\n'.join(str(item) for item in value)
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, indent=2)
    if value is None:
        return ''
    return str(value)


def view_template(artifact: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Return the template and context that render one artifact's view."""
    artifact_type = artifact['artifactType']
    if artifact_type == 'review-session':
        return (
            'review-session.template.md',
            {
                'reviewId': artifact['reviewId'],
                'status': artifact['status'],
                'schemaVersion': artifact['schemaVersion'],
                'changeType': artifact['change']['changeType'],
                'changedBy': artifact['change']['changedBy'],
                'securityTouch': artifact['change']['securityTouch'],
                'scope': json.dumps(
                    artifact.get('scope', {'mode': 'inferred'})
                ),
                'changedFiles': [
                    f'- {item}' for item in artifact['changedFiles']
                ],
                'stats': [
                    f'- total_items: {artifact["statistics"]["totalItems"]}',
                    f'- completed_items: {artifact["statistics"]["completedItems"]}',
                    f'- findings: {artifact["statistics"]["findingCount"]}',
                    f'- blocking_findings: {artifact["statistics"]["blockingFindingCount"]}',
                ],
            },
        )
    if artifact_type == 'review-plan':
        item_lines = []
        for item in artifact['items']:
            item_lines.extend(
                [
                    f'## {item["itemId"]} - {item["topic"]}',
                    f'- status: {item["status"]}',
                    f'- priority: {item["priority"]}',
                    f'- pack: {item["packId"]}',
                    f'- files: {", ".join(item["files"])}',
                    f'- skills: {", ".join(item["skills"]) or "none"}',
                    f'- checklists: {", ".join(item["checklists"])}',
                ],
            )
            if item['expansions']:
                item_lines.append('- expansions:')
                item_lines.extend(
                    f'  - {entry["reason"]} -> {", ".join(entry["files"])}'
                    for entry in item['expansions']
                )
        return (
            'review-plan.template.md',
            {
                'reviewId': artifact['reviewId'],
                'status': artifact['status'],
                'schemaVersion': artifact['schemaVersion'],
                'items': item_lines,
            },
        )
    if artifact_type == 'finding':
        location = artifact['evidence']['file']
        line = artifact['evidence'].get('line')
        if line is not None:
            location = f'{location}:{line}'
        return (
            'finding.template.md',
            {
                'reviewId': artifact['reviewId'],
                'findingId': artifact['findingId'],
                'status': artifact['status'],
                'severity': artifact['severity'],
                'confidence': artifact['confidence'],
                'topic': artifact['topic'],
                'location': location,
                'summary': artifact['summary'],
                'impact': artifact['impact'],
                'recommendedAction': artifact['recommendedAction'],
                'blocking': str(artifact['blocking']).lower(),
            },
        )
    if artifact_type == 'gate-report':
        gate_lines = []
        for gate in artifact['gates']:
            gate_lines.extend(
                [
                    f'## {gate["gateId"]}',
                    f'- status: {gate["status"]}',
                    f'- blocking: {str(gate["blocking"]).lower()}',
                    f'- classification: {gate.get("classification", "code")}',
                    f'- exit_code: {gate["exitCode"]}',
                    f'- command: {gate["command"]}',
                    f'- duration_seconds: {gate["durationSeconds"]}',
                ],
            )
        return (
            'gate-report.template.md',
            {
                'reviewId': artifact['reviewId'],
                'status': artifact['status'],
                'schemaVersion': artifact['schemaVersion'],
                'effectiveProfile': artifact.get('effectiveProfile', ''),
                'gates': gate_lines,
            },
        )
    if artifact_type == 'security-handoff':
        return (
            'security-handoff.template.md',
            {
                'reviewId': artifact['reviewId'],
                'status': artifact['status'],
                'targetAgent': artifact['targetAgent'],
                'reviewedBy': artifact.get('reviewedBy', ''),
                'reviewSummary': artifact.get('reviewSummary', ''),
                'reason': artifact['reason'],
                'affectedFiles': [
                    f'- {item}' for item in artifact['affectedFiles']
                ],
                'evidenceIds': [
                    f'- {item}' for item in artifact['evidenceIds']
                ],
            },
        )
    if artifact_type == 'verdict':
        return (
            'verdict.template.md',
            {
                'reviewId': artifact['reviewId'],
                'status': artifact['status'],
                'verdict': artifact['verdict'],
                'summary': artifact['summary'],
                'blockingReasons': [
                    f'- {item}' for item in artifact['blockingReasons']
                ],
                'advisories': [f'- {item}' for item in artifact['advisories']],
                'securityOutcome': artifact.get(
                    'securityOutcome', 'not_requested'
                ),
            },
        )
    raise ArtifactError(f'unsupported view for {artifact_type}')
