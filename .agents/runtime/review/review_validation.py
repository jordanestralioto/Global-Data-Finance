"""Field and status checks of each review artifact type.

The checks run after an artifact is migrated and its schema is known to be
installed. They raise ``ArtifactError`` naming the first violated field or
status; the pack registry a plan item must reference is passed in.
"""

from __future__ import annotations

from typing import Any

from review_contract import (
    FINDING_CONFIDENCE,
    FINDING_SEVERITIES,
    FINDING_STATUSES,
    GATE_REPORT_STATUSES,
    GATE_STATUSES,
    PLAN_ITEM_STATUSES,
    PLAN_STATUSES,
    SECURITY_HANDOFF_STATUSES,
    SESSION_STATUSES,
    VERDICT_STATUSES,
    VERDICT_VALUES,
    ArtifactError,
)


def validate_status(name: str, value: str, allowed: set[str]) -> None:
    if value not in allowed:
        raise ArtifactError(
            f'{name} must be one of {sorted(allowed)}, got {value!r}'
        )


def expect_fields(payload: dict[str, Any], fields: list[str]) -> None:
    missing = [field for field in fields if field not in payload]
    if missing:
        raise ArtifactError(f'missing required fields: {", ".join(missing)}')


def validate_review_session(payload: dict[str, Any]) -> None:
    validate_status(
        'review-session.status', payload['status'], SESSION_STATUSES
    )
    expect_fields(
        payload,
        ['createdAt', 'updatedAt', 'change', 'changedFiles', 'statistics'],
    )
    expect_fields(
        payload['change'], ['changeType', 'changedBy', 'securityTouch']
    )
    expect_fields(
        payload['statistics'],
        [
            'totalItems',
            'completedItems',
            'findingCount',
            'blockingFindingCount',
        ],
    )


def validate_review_plan(
    payload: dict[str, Any], pack_registry: dict[str, Any]
) -> None:
    validate_status('review-plan.status', payload['status'], PLAN_STATUSES)
    expect_fields(payload, ['createdAt', 'updatedAt', 'items'])
    for item in payload['items']:
        expect_fields(
            item,
            [
                'itemId',
                'topic',
                'priority',
                'packId',
                'status',
                'files',
                'skills',
                'checklists',
                'contextFiles',
                'expansions',
            ],
        )
        validate_status(
            'review-plan.items.status', item['status'], PLAN_ITEM_STATUSES
        )
        if item['packId'] not in pack_registry:
            raise ArtifactError(f'unknown packId {item["packId"]!r}')


def validate_finding(payload: dict[str, Any]) -> None:
    validate_status('finding.status', payload['status'], FINDING_STATUSES)
    validate_status(
        'finding.severity', payload['severity'], FINDING_SEVERITIES
    )
    validate_status(
        'finding.confidence', payload['confidence'], FINDING_CONFIDENCE
    )
    expect_fields(
        payload,
        [
            'findingId',
            'topic',
            'summary',
            'impact',
            'recommendedAction',
            'blocking',
            'evidence',
        ],
    )
    expect_fields(payload['evidence'], ['file', 'snippet'])


def validate_gate_report(payload: dict[str, Any]) -> None:
    validate_status(
        'gate-report.status', payload['status'], GATE_REPORT_STATUSES
    )
    expect_fields(payload, ['createdAt', 'updatedAt', 'gates'])
    for gate in payload['gates']:
        expect_fields(
            gate,
            [
                'gateId',
                'label',
                'command',
                'blocking',
                'status',
                'startedAt',
                'finishedAt',
                'durationSeconds',
                'exitCode',
                'outcome',
            ],
        )
        validate_status('gate.status', gate['status'], GATE_STATUSES)


def validate_security_handoff(payload: dict[str, Any]) -> None:
    validate_status(
        'security-handoff.status', payload['status'], SECURITY_HANDOFF_STATUSES
    )
    expect_fields(
        payload,
        [
            'createdAt',
            'updatedAt',
            'targetAgent',
            'requestedBy',
            'reason',
            'affectedFiles',
            'evidenceIds',
        ],
    )


def validate_verdict(payload: dict[str, Any]) -> None:
    validate_status('verdict.status', payload['status'], VERDICT_STATUSES)
    validate_status('verdict.value', payload['verdict'], VERDICT_VALUES)
    expect_fields(
        payload, ['summary', 'blockingReasons', 'advisories', 'metrics']
    )


def validate_payload(
    payload: dict[str, Any], pack_registry: dict[str, Any]
) -> None:
    """Check the protocol fields of one artifact of a known type."""
    artifact_type = payload['artifactType']
    if artifact_type == 'review-plan':
        validate_review_plan(payload, pack_registry)
        return
    validators = {
        'review-session': validate_review_session,
        'finding': validate_finding,
        'gate-report': validate_gate_report,
        'security-handoff': validate_security_handoff,
        'verdict': validate_verdict,
    }
    validators[artifact_type](payload)
