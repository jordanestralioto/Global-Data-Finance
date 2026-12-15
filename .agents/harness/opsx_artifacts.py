"""Artifact graph of the OPSX schema and the state of one change.

The schema orders artifacts by their ``requires`` edges. A change directory
then holds some of those artifacts and a ``tasks.md`` checklist; this module
derives each artifact's ``done``, ``ready`` or ``blocked`` state, the task
progress, and the context an implementer receives before ``apply``. It
reads only the change directory and the schema it is handed.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from harness.change_manifest import load_change_manifest
from harness.decision_source import DATE_RE

CHECKBOX_RE = re.compile(r'^\s*- \[([ xX])\]\s+(.*)$')


def schema_artifacts(schema: dict[str, Any]) -> list[dict[str, Any]]:
    artifacts = schema.get('artifacts', [])
    return artifacts if isinstance(artifacts, list) else []


def artifact_by_id(schema: dict[str, Any], artifact_id: str) -> dict[str, Any]:
    for artifact in schema_artifacts(schema):
        if artifact.get('id') == artifact_id:
            return artifact
    raise KeyError(artifact_id)


def ordered_artifacts(schema: dict[str, Any]) -> list[dict[str, Any]]:
    """Ordem topologica, empate resolvido pelo id em ordem alfabetica."""
    pending = {
        a['id']: set(a.get('requires', [])) for a in schema_artifacts(schema)
    }
    by_id = {a['id']: a for a in schema_artifacts(schema)}
    ordered: list[dict[str, Any]] = []
    while pending:
        ready = sorted(name for name, deps in pending.items() if not deps)
        if not ready:
            raise ValueError('ciclo no grafo de artefatos do schema')
        for name in ready:
            ordered.append(by_id[name])
            del pending[name]
        for deps in pending.values():
            deps.difference_update(ready)
    return ordered


def unlocked_by(schema: dict[str, Any], artifact_id: str) -> list[str]:
    return sorted(
        artifact['id']
        for artifact in schema_artifacts(schema)
        if artifact_id in artifact.get('requires', [])
    )


def count_tasks(change_dir: Path) -> tuple[int, int]:
    path = change_dir / 'tasks.md'
    if not path.is_file():
        return 0, 0
    total = 0
    complete = 0
    for line in path.read_text(encoding='utf-8').splitlines():
        match = CHECKBOX_RE.match(line)
        if match:
            total += 1
            complete += match.group(1).lower() == 'x'
    return complete, total


def created_date(change_dir: Path) -> str:
    created = load_change_manifest(change_dir).get('created')
    if isinstance(created, str) and DATE_RE.fullmatch(created):
        return created
    return '0000-00-00'


def artifact_exists(change_dir: Path, generates: str) -> bool:
    if any(token in generates for token in ('*', '?')):
        return any(change_dir.glob(generates))
    return (change_dir / generates).is_file()


def artifact_states(
    change_dir: Path, schema: dict[str, Any]
) -> dict[str, str]:
    done = {
        artifact['id']: artifact_exists(change_dir, artifact['generates'])
        for artifact in schema_artifacts(schema)
    }
    states: dict[str, str] = {}
    for artifact in schema_artifacts(schema):
        name = artifact['id']
        if done[name]:
            states[name] = 'done'
        elif all(done.get(dep, False) for dep in artifact.get('requires', [])):
            states[name] = 'ready'
        else:
            states[name] = 'blocked'
    return states


def _apply_context_path(
    change_dir: Path, generates: str
) -> tuple[str | list[str], list[dict[str, str]]]:
    """Resolve one apply context entry and report missing files."""
    if not any(token in generates for token in ('*', '?', '[')):
        path = change_dir / generates
        if path.is_file():
            return str(path), []
        return [], [
            {
                'code': 'apply-context-missing',
                'message': f'Context file does not exist: {path}.',
            }
        ]
    paths = sorted(
        (path for path in change_dir.glob(generates) if path.is_file()),
        key=lambda path: path.relative_to(change_dir).as_posix(),
    )
    if paths:
        return [str(path) for path in paths], []
    return [], [
        {
            'code': 'apply-context-glob-empty',
            'message': f'Context glob does not match any file: {generates}.',
        }
    ]


def apply_payload(change_dir: Path, schema: dict[str, Any]) -> dict[str, Any]:
    """Describe apply readiness; the caller adds the schema instruction."""
    states = artifact_states(change_dir, schema)
    complete, total = count_tasks(change_dir)
    tasks: list[dict[str, Any]] = []
    tasks_file = change_dir / schema['apply']['tracks']
    if tasks_file.is_file():
        for line in tasks_file.read_text(encoding='utf-8').splitlines():
            match = CHECKBOX_RE.match(line)
            if match:
                tasks.append(
                    {
                        'id': str(len(tasks) + 1),
                        'description': match.group(2).strip(),
                        'done': match.group(1).lower() == 'x',
                    }
                )
    requires = schema['apply']['requires']
    ready = all(states.get(dep) == 'done' for dep in requires)
    context_files: dict[str, str | list[str]] = {}
    context_findings: list[dict[str, str]] = []
    for artifact in schema_artifacts(schema):
        context_path, findings = _apply_context_path(
            change_dir, artifact['generates']
        )
        context_files[artifact['id']] = context_path
        context_findings.extend(
            {'artifact': artifact['id'], **finding} for finding in findings
        )
    return {
        'changeName': change_dir.name,
        'changeDir': str(change_dir),
        'schemaName': schema['name'],
        'contextFiles': context_files,
        'contextFindings': context_findings,
        'progress': {
            'total': total,
            'complete': complete,
            'remaining': total - complete,
        },
        'tasks': tasks,
        'state': 'ready' if ready and not context_findings else 'blocked',
    }
