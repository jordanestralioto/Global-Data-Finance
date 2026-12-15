"""Reading the consumer-owned manifest ``.agents/harness.json``.

A manifest pins the central version and names components individually in
fixed lists. This module validates its shape and resolves every listed
name to one catalog component id, applying the review-owner indirection,
refusing base directories and unconditionally installed commands, and
naming the shipped migration of a retired component.

The catalog, review owner and migrations are read through
``harness/selection`` at call time, so a caller that substitutes those
sources there governs manifest resolution too.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from harness import selection

MANIFEST_LISTS = (
    'skills',
    'agents',
    'workflows',
    'review',
    'runtime',
    'tools',
)
INSTALLED_COMMANDS = frozenset(
    {'opsx', 'opsx-handoff', 'opsx-sync', 'sabatina'}
)


def _validate_manifest_lists(
    path: Path, raw_components: dict[object, object]
) -> None:
    for list_name in raw_components:
        if list_name not in MANIFEST_LISTS:
            raise selection.SelectionError(
                f'{path}: unknown list {list_name!r}'
            )
    for list_name in MANIFEST_LISTS:
        if list_name not in raw_components:
            raise selection.SelectionError(
                f'{path}: components lacks the required list {list_name!r}'
            )


def _manifest_payload(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError as exc:
        raise selection.SelectionError(f'manifest missing at {path}') from exc
    except json.JSONDecodeError as exc:
        raise selection.SelectionError(f'{path}: {exc}') from exc
    if not isinstance(payload, dict):
        raise selection.SelectionError(
            f'{path}: manifest must be a JSON object'
        )

    for key in payload:
        if key not in ('version', 'components'):
            msg = (
                'unknown key "profiles"; components are selected individually '
                'and no profile or bundle exists'
                if key == 'profiles'
                else f'unknown key {key!r}'
            )
            raise selection.SelectionError(f'{path}: {msg}')
    return payload


def load_manifest(path: Path) -> selection.Manifest:
    payload = _manifest_payload(path)
    version = payload.get('version')
    if not isinstance(version, str) or not version:
        raise selection.SelectionError(f'{path}: "version" must be a string')

    raw_components = payload.get('components')
    if raw_components is None:
        raise selection.SelectionError(f'{path}: "components" is missing')
    if not isinstance(raw_components, dict):
        raise selection.SelectionError(
            f'{path}: "components" must be an object'
        )

    _validate_manifest_lists(path, raw_components)

    catalog = selection.load_catalog()
    review_owner = selection.load_review_owner()
    migrations = selection.load_component_migrations()
    selected: set[str] = set()
    for list_name in MANIFEST_LISTS:
        names = raw_components.get(list_name)
        if not isinstance(names, list) or not all(
            isinstance(item, str) for item in names
        ):
            raise selection.SelectionError(
                f'{path}: {list_name!r} must be a list'
            )
        for name in names:
            selected.add(
                _resolve_name(
                    path, catalog, list_name, name, review_owner, migrations
                )
            )
    return selection.Manifest(version=version, selection=frozenset(selected))


def _resolve_review_name(
    manifest_path: Path, name: str, review_owner: str | None
) -> str:
    if review_owner is None:
        raise selection.SelectionError(
            f'{manifest_path}: review unit is retired; remove '
            f'{name!r} from "review" or use its shipped migration'
        )
    expected_name = selection.review_owner_name(review_owner)
    if name != expected_name:
        raise selection.SelectionError(
            f'{manifest_path}: "review" accepts only '
            f'"{expected_name}", not {name!r}'
        )
    return review_owner


def _resolve_name(
    manifest_path: Path,
    catalog: dict[str, selection.CatalogEntry],
    list_name: str,
    name: str,
    review_owner: str | None,
    migrations: dict[str, dict[str, Any]] | None = None,
) -> str:
    if name in selection.BASE_DIRS:
        raise selection.SelectionError(
            f'{manifest_path}: {name!r} is a base directory, not a '
            'selectable component'
        )
    if list_name == 'review':
        return _resolve_review_name(manifest_path, name, review_owner)
    if list_name == 'tools' and name in INSTALLED_COMMANDS:
        raise selection.SelectionError(
            f'{manifest_path}: {name!r} is installed unconditionally with '
            'the distribution and is not a selectable component'
        )
    component_id = f'{list_name}/{name}'
    if component_id not in catalog:
        if migrations is not None and component_id in migrations:
            rec = migrations[component_id]
            action, msg = rec.get('action'), rec.get('message', '')
            rep = f' -> {r}' if (r := rec.get('replacement')) else ''
            raise selection.SelectionError(
                f'{manifest_path}: {component_id} is retired ({action}{rep}): {msg}'
            )
        raise selection.SelectionError(
            f'{manifest_path}: unknown component {component_id}'
        )
    return component_id
