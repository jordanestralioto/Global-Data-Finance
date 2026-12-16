#!/usr/bin/env python3
"""Shared runtime for the project-agnostic review protocol.

This module resolves everything that depends on where the runtime is
installed: the repository and session roots, the review owner, its
templates and schemas, and the pack registry. The protocol contract, the
artifact checks and the view templates live in ``review_contract``,
``review_validation`` and ``review_views``, which depend on no location.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from path_hints import detect_path_hints
from review_contract import (
    CURRENT_SCHEMA_VERSION,
    ArtifactError,
    artifact_filename,
    make_review_id,
    migrate_artifact,
    now_iso,
    view_filename,
)
from review_validation import expect_fields, validate_payload
from review_views import render_template_file, view_template

from harness.paths import repo_root
from harness.selection import load_review_owner

# Derived from this file rather than imported from harness.paths, so a
# projected copy resolves the consumer's own .agents tree (and SKILLS_ROOT its
# installed skills) even when another harness package is already imported.
HARNESS_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = repo_root()
AGENTS_ROOT = HARNESS_ROOT
SESSIONS_ROOT = REPO_ROOT / '.agents' / 'sessions'
REVIEW_RUNTIME_ROOT = AGENTS_ROOT / 'runtime' / 'review'
SKILLS_ROOT = AGENTS_ROOT / 'skills'
LINT_AND_VALIDATE_ROOT = SKILLS_ROOT / 'lint-and-validate'
REVIEW_OWNER_PATH = AGENTS_ROOT / 'harness' / 'review-owner.json'
REVIEW_OWNER = load_review_owner(REVIEW_OWNER_PATH)
REVIEW_OWNER_ROOT = (
    SKILLS_ROOT / REVIEW_OWNER.split('/', 1)[1] if REVIEW_OWNER else None
)
PACK_REGISTRY_PATH = REVIEW_RUNTIME_ROOT / 'pack-registry.json'

TEMPLATE_PATHS = {
    'gate-report.template.md': (
        LINT_AND_VALIDATE_ROOT / 'templates/gate-report.template.md'
    ),
}

ARTIFACT_SCHEMA_PATHS = {
    'gate-report': LINT_AND_VALIDATE_ROOT / 'schemas/gate-report.schema.json',
}

if REVIEW_OWNER_ROOT is not None:
    TEMPLATE_PATHS.update(
        {
            'review-session.template.md': REVIEW_OWNER_ROOT
            / 'templates'
            / 'review-session.template.md',
            'review-plan.template.md': REVIEW_OWNER_ROOT
            / 'templates'
            / 'review-plan.template.md',
            'finding.template.md': REVIEW_OWNER_ROOT
            / 'templates'
            / 'finding.template.md',
            'security-handoff.template.md': REVIEW_OWNER_ROOT
            / 'templates'
            / 'security-handoff.template.md',
            'verdict.template.md': REVIEW_OWNER_ROOT
            / 'templates'
            / 'verdict.template.md',
            'review-summary.template.md': REVIEW_OWNER_ROOT
            / 'templates'
            / 'review-summary.template.md',
        }
    )
    ARTIFACT_SCHEMA_PATHS.update(
        {
            'review-session': REVIEW_OWNER_ROOT
            / 'schemas'
            / 'review-session.schema.json',
            'review-plan': REVIEW_OWNER_ROOT
            / 'schemas'
            / 'review-plan.schema.json',
            'finding': REVIEW_OWNER_ROOT / 'schemas' / 'finding.schema.json',
            'security-handoff': REVIEW_OWNER_ROOT
            / 'schemas'
            / 'security-handoff.schema.json',
            'verdict': REVIEW_OWNER_ROOT / 'schemas' / 'verdict.schema.json',
        }
    )

PACK_REGISTRY = (
    json.loads(PACK_REGISTRY_PATH.read_text(encoding='utf-8'))
    if REVIEW_OWNER is not None
    else {}
)


def normalize_repo_path(value: str) -> str:
    path = Path(value)
    candidate = path if path.is_absolute() else REPO_ROOT / path
    try:
        return candidate.resolve().relative_to(REPO_ROOT.resolve()).as_posix()
    except ValueError as exc:
        raise ArtifactError(
            f'repository path must stay inside the repository: {value!r}'
        ) from exc


def normalize_paths(values: list[str]) -> list[str]:
    return sorted({normalize_repo_path(value) for value in values})


def resolve_session_dir(
    review_id: str | None = None, session_dir: str | None = None
) -> Path:
    if session_dir:
        path = Path(session_dir)
        if not path.is_absolute():
            path = REPO_ROOT / path
        return path.resolve()
    if not review_id:
        review_id = make_review_id()
    return (SESSIONS_ROOT / review_id).resolve()


def ensure_session_layout(session_dir: Path) -> None:
    for child in (
        session_dir,
        session_dir / 'artifacts',
        session_dir / 'artifacts' / 'findings',
        session_dir / 'views',
        session_dir / 'views' / 'findings',
        session_dir / 'logs',
    ):
        child.mkdir(parents=True, exist_ok=True)


def load_json(path: Path) -> dict[str, Any]:
    with path.open('r', encoding='utf-8') as handle:
        payload: dict[str, Any] = json.load(handle)
    return payload


def dump_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', encoding='utf-8') as handle:
        json.dump(payload, handle, ensure_ascii=True, indent=2)
        handle.write('\n')


def render_template(template_name: str, context: dict[str, Any]) -> str:
    return render_template_file(TEMPLATE_PATHS, template_name, context)


def render_human_view(artifact: dict[str, Any]) -> str:
    return render_template(*view_template(artifact))


def write_view(session_dir: Path, artifact: dict[str, Any]) -> Path:
    artifact_type = artifact['artifactType']
    artifact_id = artifact.get('findingId')
    output_path = session_dir / view_filename(artifact_type, artifact_id)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(render_human_view(artifact), encoding='utf-8')
    return output_path


def load_or_migrate_artifact(
    session_dir: Path, artifact_type: str, artifact_id: str | None = None
) -> dict[str, Any]:
    path = session_dir / artifact_filename(artifact_type, artifact_id)
    payload = load_json(path)
    migrated = migrate_artifact(payload)
    validate_artifact(migrated)
    if migrated != payload:
        dump_json(path, migrated)
        write_view(session_dir, migrated)
    return migrated


def validate_artifact(payload: dict[str, Any]) -> None:
    expect_fields(
        payload, ['artifactType', 'schemaVersion', 'reviewId', 'status']
    )
    if payload['schemaVersion'] != CURRENT_SCHEMA_VERSION:
        raise ArtifactError('artifact must be migrated before validation')
    schema_path = ARTIFACT_SCHEMA_PATHS.get(payload['artifactType'])
    if schema_path is None:
        raise ArtifactError(
            f'unknown artifact type: {payload["artifactType"]}'
        )
    if not schema_path.exists():
        raise ArtifactError(f'missing schema: {schema_path}')
    validate_payload(payload, PACK_REGISTRY)


def save_artifact(session_dir: Path, artifact: dict[str, Any]) -> Path:
    validate_artifact(artifact)
    path = session_dir / artifact_filename(
        artifact['artifactType'], artifact.get('findingId')
    )
    dump_json(path, artifact)
    write_view(session_dir, artifact)
    return path


def list_findings(session_dir: Path) -> list[dict[str, Any]]:
    findings_dir = session_dir / 'artifacts' / 'findings'
    if not findings_dir.exists():
        return []
    return [
        load_or_migrate_artifact(session_dir, 'finding', path.stem)
        for path in sorted(findings_dir.glob('*.json'))
    ]


def update_session_statistics(session_dir: Path) -> dict[str, Any]:
    session = load_or_migrate_artifact(session_dir, 'review-session')
    plan = load_or_migrate_artifact(session_dir, 'review-plan')
    findings = list_findings(session_dir)
    session['statistics'] = {
        'totalItems': len(plan['items']),
        'completedItems': sum(
            1 for item in plan['items'] if item['status'] == 'completed'
        ),
        'findingCount': len(findings),
        'blockingFindingCount': sum(
            1 for finding in findings if finding['blocking']
        ),
    }
    session['updatedAt'] = now_iso()
    save_artifact(session_dir, session)
    return session


def detect_packs(changed_files: list[str], security_touch: str) -> list[str]:
    if not PACK_REGISTRY:
        return []
    matched = set()
    for file_path in changed_files:
        matched.update(detect_path_hints(file_path, security_touch))
    return sorted(matched, key=lambda name: -PACK_REGISTRY[name]['priority'])


def installed_pack_skills(skills: list[str], skills_root: Path) -> list[str]:
    """Return the pack skills installed under ``skills_root``, in order.

    A pack names every skill that can guide its review, but a project holds
    only the skills it selected plus those the review owner requires. A plan
    item never sends the reviewer to a skill the project lacks, so an item
    may list no skill at all.
    """
    return [
        name for name in skills if (skills_root / name / 'SKILL.md').is_file()
    ]


def build_plan_items(
    changed_files: list[str],
    security_touch: str,
    extra_packs: list[str] | None = None,
) -> list[dict[str, Any]]:
    normalized_files = normalize_paths(changed_files)
    if not PACK_REGISTRY:
        return []
    requested = set(extra_packs or [])
    unknown = requested - PACK_REGISTRY.keys()
    if unknown:
        raise ArtifactError(f'Unknown risk packs: {sorted(unknown)}')
    packs = set(detect_packs(normalized_files, security_touch)) | requested
    items = []
    for index, pack_id in enumerate(
        sorted(packs, key=lambda name: -PACK_REGISTRY[name]['priority']),
        start=1,
    ):
        pack = PACK_REGISTRY[pack_id]
        item_files = [
            file_path
            for file_path in normalized_files
            if pack_id in requested
            or pack_id in detect_packs([file_path], security_touch)
        ]
        items.append(
            {
                'itemId': f'RVI-{index:03d}',
                'topic': pack['topic'],
                'priority': pack['priority'],
                'packId': pack_id,
                'status': 'pending',
                'files': item_files,
                'skills': installed_pack_skills(pack['skills'], SKILLS_ROOT),
                'checklists': pack['checklists'],
                'contextFiles': item_files,
                'expansions': [],
            },
        )
    return items


def validate_context_expansion(
    existing_files: list[str], requested_files: list[str]
) -> list[str]:
    normalized_existing = [Path(path) for path in existing_files]
    approved = []
    for raw_file in requested_files:
        candidate = Path(normalize_repo_path(raw_file))
        if candidate.as_posix() in {
            path.as_posix() for path in normalized_existing
        }:
            approved.append(candidate.as_posix())
            continue
        allowed = False
        for current in normalized_existing:
            same_parent = candidate.parent == current.parent
            parent_child = (
                candidate.parent == current or current.parent == candidate
            )
            near_subtree = (
                len(candidate.parents) > 1
                and candidate.parents[1] == current.parent
            ) or (
                len(current.parents) > 1
                and current.parents[1] == candidate.parent
            )
            same_stem = candidate.stem == current.stem
            if same_parent or parent_child or near_subtree or same_stem:
                allowed = True
                break
        if not allowed:
            raise ArtifactError(
                f'context expansion must stay adjacent to current evidence, got {candidate.as_posix()}',
            )
        approved.append(candidate.as_posix())
    approved = sorted(set(approved))
    if len(approved) > 3:
        raise ArtifactError(
            'context expansion supports at most 3 extra files per request'
        )
    return approved
