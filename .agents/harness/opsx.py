#!/usr/bin/env python3
"""CLI repo-native do workflow OPSX.

Substitui o binario global `openspec` pelos verbos que os prompts em
`workflows/` realmente consomem, sem depender de runtime externo. O
formato JSON e compativel com o do CLI anterior; o baseline capturado em
`tests/fixtures/opsx_baseline/` e o contrato provado pelos testes.

Subcomandos:
  list          changes ativas, com progresso de tasks.
  status        estado dos artefatos de uma change.
  instructions  instrucao autoral do artefato, com context e rules do projeto.
  new           scaffold de uma change nova.
  validate      formato de requirement/scenario das specs principais.

O schema mora em `openspec/schema/` e pertence a este repositorio.
"""

from __future__ import annotations

import argparse
import datetime
import json
import re
import sys
from pathlib import Path
from typing import Any

from harness import (
    change_manifest,
    decision_provenance,
    handoff_config,
    opsx_specs,
)
from harness.handoff_repository import (
    current_repository_fingerprint,
    evidence_exclusions,
)
from harness.opsx_artifacts import (
    apply_payload,
    artifact_by_id,
    artifact_states,
    count_tasks,
    created_date,
    ordered_artifacts,
    unlocked_by,
)
from harness.opsx_parser import build_parser
from harness.opsx_yaml import parse_config_yaml
from harness.paths import HARNESS_ROOT

REPO_ROOT: Path = handoff_config.REPO_ROOT
CHANGES_ROOT: Path = handoff_config.CHANGES_ROOT
NON_CHANGE_DIRS: frozenset[str] = frozenset(change_manifest.NON_CHANGE_DIRS)
SUPPORTED_SCHEMA: str = handoff_config.SUPPORTED_SCHEMA

SPECS_ROOT = REPO_ROOT / 'openspec' / 'specs'
# The schema ships with the harness; specs and config belong to the
# repository being operated on.
SCHEMA_ROOT = HARNESS_ROOT / 'openspec' / 'schema'
CONFIG_PATH = REPO_ROOT / 'openspec' / 'config.yaml'

APPLY_ID = 'apply'
CHANGE_NAME_RE = re.compile(r'^[a-z0-9]+(?:-[a-z0-9]+)*$')

EXIT_OK = 0
EXIT_FINDINGS = 1
EXIT_USAGE = 2


def load_authoring_config() -> tuple[str, dict[str, list[str]]]:
    """Devolve o overlay autoral do projeto: `context` e `rules`.

    `parse_config_yaml` preserva o newline final que o bloco `|` do YAML
    carrega; a emissao remove esse newline para manter a saida identica a do
    CLI anterior, que o cortava.
    """
    if not CONFIG_PATH.is_file():
        return '', {}
    data = parse_config_yaml(CONFIG_PATH.read_text(encoding='utf-8'))
    context = data.get('context', '')
    rules = data.get('rules', {})
    return (
        context.rstrip('\n') if isinstance(context, str) else '',
        rules if isinstance(rules, dict) else {},
    )


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------


def load_schema() -> dict[str, Any]:
    path = SCHEMA_ROOT / f'{SUPPORTED_SCHEMA}.json'
    if not path.is_file():
        raise FileNotFoundError(f'schema ausente: {path}')
    schema: dict[str, Any] = json.loads(path.read_text(encoding='utf-8'))
    return schema


def _schema_text(kind: str, name: str) -> str:
    path = SCHEMA_ROOT / kind / name
    if not path.is_file():
        raise FileNotFoundError(f'arquivo de schema ausente: {path}')
    return path.read_text(encoding='utf-8').rstrip('\n')


# ---------------------------------------------------------------------------
# Changes
# ---------------------------------------------------------------------------


def iter_change_dirs() -> list[Path]:
    return change_manifest.iter_change_dirs(CHANGES_ROOT)


def resolve_change(name: str) -> Path:
    path = CHANGES_ROOT / name
    if not path.is_dir() or name in NON_CHANGE_DIRS:
        raise FileNotFoundError(f'change nao encontrada: {name}')
    return path


def validate_decision_source(
    change_dir: Path, change_dirs: list[Path] | None = None
) -> tuple[dict[str, object] | None, list[dict[str, str]]]:
    """Bind shared provenance validation to the CLI's target repository."""
    decision_dirs = (
        change_dirs
        if change_dirs is not None
        else change_manifest.iter_decision_change_dirs(CHANGES_ROOT)
    )
    return decision_provenance.validate_decision_source(
        REPO_ROOT, change_dir, decision_dirs
    )


def cmd_preflight(args: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    change_dir = resolve_change(args.change)
    source, findings = validate_decision_source(change_dir)
    return (
        EXIT_FINDINGS if findings else EXIT_OK,
        {
            'changeName': change_dir.name,
            'status': 'error' if findings else 'ok',
            'decisionSource': source,
            'findings': findings,
        },
    )


def cmd_fingerprint(args: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    change_dir = resolve_change(args.change)
    return EXIT_OK, {
        'changeName': change_dir.name,
        'repositoryFingerprint': current_repository_fingerprint(
            exclude_paths=evidence_exclusions()
        ),
    }


# ---------------------------------------------------------------------------
# Subcomandos
# ---------------------------------------------------------------------------


def cmd_list(_: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    changes: list[dict[str, Any]] = []
    for change_dir in iter_change_dirs():
        complete, total = count_tasks(change_dir)
        if total == 0:
            state = 'no-tasks'
        elif complete >= total:
            state = 'complete'
        else:
            state = 'in-progress'
        changes.append(
            {
                'name': change_dir.name,
                'completedTasks': complete,
                'totalTasks': total,
                'lastModified': f'{created_date(change_dir)}T00:00:00.000Z',
                'status': state,
            }
        )
    changes.sort(key=lambda item: str(item['name']))
    changes.sort(key=lambda item: str(item['lastModified']), reverse=True)
    return EXIT_OK, {'changes': changes}


def cmd_status(args: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    schema = load_schema()
    change_dir = resolve_change(args.change)
    states = artifact_states(change_dir, schema)
    artifacts = [
        {
            'id': artifact['id'],
            'outputPath': artifact['generates'],
            'status': states[artifact['id']],
        }
        for artifact in ordered_artifacts(schema)
    ]
    return EXIT_OK, {
        'changeName': change_dir.name,
        'schemaName': schema['name'],
        'isComplete': all(item['status'] == 'done' for item in artifacts),
        'applyRequires': list(schema['apply']['requires']),
        'artifacts': artifacts,
    }


def cmd_instructions(args: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    schema = load_schema()
    change_dir = resolve_change(args.change)
    if args.artifact == APPLY_ID:
        payload = apply_payload(change_dir, schema)
        payload['instruction'] = _schema_text(
            'instructions', schema['apply']['instruction']
        )
        return (
            EXIT_FINDINGS if payload['contextFindings'] else EXIT_OK,
            payload,
        )
    artifact = artifact_by_id(schema, args.artifact)
    states = artifact_states(change_dir, schema)
    context, rules = load_authoring_config()
    dependencies = [
        {
            'id': dep,
            'done': states.get(dep) == 'done',
            'path': artifact_by_id(schema, dep)['generates'],
            'description': artifact_by_id(schema, dep)['description'],
        }
        for dep in artifact.get('requires', [])
    ]
    return EXIT_OK, {
        'changeName': change_dir.name,
        'artifactId': artifact['id'],
        'schemaName': schema['name'],
        'changeDir': str(change_dir),
        'outputPath': artifact['generates'],
        'description': artifact['description'],
        'instruction': _schema_text('instructions', artifact['instruction']),
        'context': context,
        'rules': rules.get(artifact['id'], []),
        'template': _schema_text('templates', artifact['template']),
        'dependencies': dependencies,
        'unlocks': unlocked_by(schema, artifact['id']),
    }


def cmd_new(args: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    schema = load_schema()
    name = args.name
    if not CHANGE_NAME_RE.match(name):
        raise ValueError(f'nome invalido (use kebab-case): {name}')
    change_dir = CHANGES_ROOT / name
    if change_dir.exists():
        raise FileExistsError(f'change ja existe: {change_dir}')
    source_type = getattr(args, 'decision_source_type', None)
    source_path = getattr(args, 'decision_source_path', None)
    source_digest = getattr(args, 'decision_source_sha256', None)
    confirmed_on = getattr(args, 'confirmed_on', None)
    decision_ids = getattr(args, 'decision_id', None) or []
    depends_on = getattr(args, 'depends_on', None) or []
    source_values = (
        source_type,
        source_path,
        source_digest,
        confirmed_on,
        decision_ids,
    )
    if not all(source_values):
        raise ValueError(
            'OpenSpec changes require type, path, sha256, confirmed_on, and at least one decision_id'
        )
    created = datetime.datetime.now(datetime.UTC).date().isoformat()
    manifest_lines = [
        f'schema: {schema["name"]}',
        f'created: {created}',
        'decision_source:',
        f'  type: {source_type}',
        f'  path: {source_path}',
        f'  sha256: {source_digest}',
        f'  confirmed_on: {confirmed_on}',
        '  decision_ids: [' + ', '.join(decision_ids) + ']',
        '  depends_on: [' + ', '.join(depends_on) + ']',
    ]
    change_dir.mkdir(parents=True)
    try:
        (change_dir / '.openspec.yaml').write_text(
            '\n'.join(manifest_lines) + '\n', encoding='utf-8'
        )
        _, findings = validate_decision_source(change_dir)
        if findings:
            summary = '; '.join(item['message'] for item in findings)
            raise ValueError(f'decision-source preflight failed: {summary}')
    except Exception:
        manifest_path = change_dir / '.openspec.yaml'
        if manifest_path.exists():
            manifest_path.unlink()
        change_dir.rmdir()
        raise
    first = ordered_artifacts(schema)[0]
    return EXIT_OK, {
        'changeName': name,
        'changeDir': str(change_dir),
        'schemaName': schema['name'],
        'created': created,
        'nextArtifact': first['id'],
    }


def cmd_validate(args: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    checked, errors = opsx_specs.validate_specs(
        SPECS_ROOT, REPO_ROOT, args.strict
    )
    return (
        EXIT_FINDINGS if errors else EXIT_OK,
        {
            'status': 'error' if errors else 'ok',
            'checked': checked,
            'strict': bool(args.strict),
            'errors': errors,
        },
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


HANDLERS = {
    'list': cmd_list,
    'status': cmd_status,
    'preflight': cmd_preflight,
    'fingerprint': cmd_fingerprint,
    'instructions': cmd_instructions,
    'new': cmd_new,
    'validate': cmd_validate,
}


def _print_human(command: str, payload: dict[str, Any]) -> None:
    if command == 'list':
        for change in payload['changes']:
            print(
                f'  {change["name"]:<45}'
                f' {change["completedTasks"]}/{change["totalTasks"]} tasks'
                f'   {change["status"]}'
            )
        return
    if command == 'status':
        print(f'{payload["changeName"]} ({payload["schemaName"]})')
        for artifact in payload['artifacts']:
            print(f'  {artifact["status"]:<8} {artifact["id"]}')
        return
    if command == 'validate':
        for error in payload['errors']:
            print(
                f'error [{error["code"]}] {error["spec"]}: {error["message"]}'
            )
        print(f'{payload["status"]} | {payload["checked"]} specs')
        return
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        code, payload = HANDLERS[args.command](args)
    except (FileNotFoundError, FileExistsError, KeyError, ValueError) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return EXIT_USAGE
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        _print_human(args.command, payload)
    return code


if __name__ == '__main__':
    sys.exit(main())
