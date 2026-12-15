"""Protocol contract of review artifacts: versions, states and transitions.

Everything here is independent of where the runtime is installed: the
current schema version, the allowed status values, the artifact and view
file layout inside a session, the migration of legacy artifacts, the
allowed status transitions, and the empty artifacts a new session starts
from.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

CURRENT_SCHEMA_VERSION = '1.0.0'

SESSION_STATUSES = {
    'initialized',
    'planned',
    'reviewing',
    'awaiting_security',
    'apply-ready',
    'completed',
    'blocked',
}
PLAN_STATUSES = {'draft', 'ready', 'in_review', 'completed'}
PLAN_ITEM_STATUSES = {'pending', 'in_review', 'completed', 'skipped'}
FINDING_STATUSES = {'open', 'accepted', 'dismissed'}
FINDING_SEVERITIES = {'blocker', 'warning', 'nit'}
FINDING_CONFIDENCE = {'high', 'medium', 'low'}
GATE_REPORT_STATUSES = {'pending', 'running', 'completed'}
GATE_STATUSES = {'pending', 'passed', 'failed', 'skipped', 'external_failure'}
VERDICT_STATUSES = {'draft', 'final'}
VERDICT_VALUES = {
    'APPROVED',
    'CHANGES_REQUIRED',
    'SECURITY_REVIEW_REQUIRED',
    'INCOMPLETE',
}
SECURITY_HANDOFF_STATUSES = {
    'pending',
    'in_review',
    'cleared',
    'changes_required',
    'waived',
}
NON_TERMINAL_SECURITY_STATUSES = {'pending', 'in_review'}


class ArtifactError(ValueError):
    """Raised when review artifacts violate the protocol contract."""


def now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def make_review_id(prefix: str = 'review') -> str:
    stamp = datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')
    return f'{prefix}-{stamp}'


def artifact_filename(
    artifact_type: str, artifact_id: str | None = None
) -> Path:
    if artifact_type == 'finding':
        if not artifact_id:
            raise ArtifactError('finding artifact requires artifact_id')
        return Path('artifacts/findings') / f'{artifact_id}.json'
    names = {
        'review-session': 'artifacts/review-session.json',
        'review-plan': 'artifacts/review-plan.json',
        'gate-report': 'artifacts/gate-report.json',
        'security-handoff': 'artifacts/security-handoff.json',
        'verdict': 'artifacts/verdict.json',
    }
    try:
        return Path(names[artifact_type])
    except KeyError as error:
        raise ArtifactError(
            f'unknown artifact type: {artifact_type}'
        ) from error


def view_filename(artifact_type: str, artifact_id: str | None = None) -> Path:
    if artifact_type == 'finding':
        if not artifact_id:
            raise ArtifactError('finding view requires artifact_id')
        return Path('views/findings') / f'{artifact_id}.md'
    names = {
        'review-session': 'views/review-session.md',
        'review-plan': 'views/review-plan.md',
        'gate-report': 'views/gate-report.md',
        'security-handoff': 'views/security-handoff.md',
        'verdict': 'views/verdict.md',
    }
    try:
        return Path(names[artifact_type])
    except KeyError as error:
        raise ArtifactError(
            f'unknown artifact type: {artifact_type}'
        ) from error


def migrate_artifact(payload: dict[str, Any]) -> dict[str, Any]:
    version = payload.get('schemaVersion')
    if version == CURRENT_SCHEMA_VERSION:
        return payload
    if version != '0.9.0':
        raise ArtifactError(
            f'incompatible-artifact: unsupported schemaVersion {version!r}',
        )
    migrated = deepcopy(payload)
    migrated['schemaVersion'] = CURRENT_SCHEMA_VERSION
    if 'type' in migrated and 'artifactType' not in migrated:
        migrated['artifactType'] = migrated.pop('type')
    if 'review_id' in migrated and 'reviewId' not in migrated:
        migrated['reviewId'] = migrated.pop('review_id')
    if migrated['artifactType'] == 'finding' and 'evidence' not in migrated:
        migrated['evidence'] = {
            'file': migrated.pop('file'),
            'line': migrated.pop('line', None),
            'snippet': migrated.pop('evidenceSnippet', ''),
        }
    return migrated


def assert_transition(
    artifact_type: str,
    current_status: str,
    next_status: str,
) -> None:
    transitions = {
        'review-session': {
            'initialized': {'planned', 'blocked', 'awaiting_security'},
            'planned': {'reviewing', 'blocked', 'awaiting_security'},
            'reviewing': {
                'awaiting_security',
                'apply-ready',
                'completed',
                'blocked',
            },
            'awaiting_security': {'apply-ready', 'completed', 'blocked'},
            'apply-ready': {
                'reviewing',
                'awaiting_security',
                'completed',
                'blocked',
            },
            'completed': {'blocked', 'awaiting_security'},
            'blocked': {'planned', 'completed', 'awaiting_security'},
        },
        'review-plan': {
            'draft': {'ready'},
            'ready': {'in_review', 'completed'},
            'in_review': {'completed'},
            'completed': set(),
        },
        'gate-report': {
            'pending': {'running', 'completed'},
            'running': {'completed'},
            'completed': set(),
        },
        'security-handoff': {
            'pending': {'in_review', 'cleared', 'changes_required', 'waived'},
            'in_review': {'cleared', 'changes_required', 'waived'},
            'cleared': {'pending'},
            'changes_required': {'pending'},
            'waived': {'pending'},
        },
        'verdict': {
            'draft': {'final'},
            'final': set(),
        },
    }
    allowed = transitions.get(artifact_type, {})
    if next_status not in allowed.get(current_status, set()):
        raise ArtifactError(
            f'invalid transition for {artifact_type}: {current_status!r} -> {next_status!r}',
        )


def build_empty_plan(review_id: str) -> dict[str, Any]:
    stamp = now_iso()
    return {
        'artifactType': 'review-plan',
        'schemaVersion': CURRENT_SCHEMA_VERSION,
        'reviewId': review_id,
        'status': 'draft',
        'createdAt': stamp,
        'updatedAt': stamp,
        'items': [],
    }


def build_empty_gate_report(review_id: str) -> dict[str, Any]:
    stamp = now_iso()
    return {
        'artifactType': 'gate-report',
        'schemaVersion': CURRENT_SCHEMA_VERSION,
        'reviewId': review_id,
        'status': 'pending',
        'createdAt': stamp,
        'updatedAt': stamp,
        'gates': [],
    }


def build_default_verdict(review_id: str) -> dict[str, Any]:
    stamp = now_iso()
    return {
        'artifactType': 'verdict',
        'schemaVersion': CURRENT_SCHEMA_VERSION,
        'reviewId': review_id,
        'status': 'draft',
        'createdAt': stamp,
        'updatedAt': stamp,
        'verdict': 'INCOMPLETE',
        'summary': 'Review ainda nao consolidado.',
        'blockingReasons': [],
        'advisories': [],
        'securityOutcome': 'not_requested',
        'metrics': {
            'blockingFindings': 0,
            'warningFindings': 0,
            'nitFindings': 0,
            'failedBlockingGates': 0,
            'failedAdvisoryGates': 0,
        },
    }
