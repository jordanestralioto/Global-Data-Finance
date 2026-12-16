"""Lock production and validation for the selective importer.

This module turns a resolution and a publication plan into the exact bytes
of ``.agents/harness.lock.json`` and validates a lock being read. The
``managedPaths`` of a lock are deletion authority, so every entry must be
derivable from the installed catalog: either a base directory or the
projected target of a declared source.

Like ``harness/selection``, it never writes a file, never runs a
subprocess and never prints; ``harness/projection`` writes the lock bytes
this module returns.
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from harness import selection

if TYPE_CHECKING:
    from harness.projection import Plan


def build_lock(
    resolution: selection.Resolution, version: str, plan: Plan
) -> bytes:
    components = [
        {
            'hasScripts': component.has_scripts,
            'hash': component.hash,
            'id': component.id,
            'selectedBy': component.selected_by,
        }
        for component in sorted(
            resolution.components, key=lambda item: item.id
        )
    ]
    replacements = [
        {'component': item.component, 'path': item.path}
        for item in sorted(plan.replacements, key=lambda item: item.path)
    ]
    payload: dict[str, Any] = {
        'centralVersion': version,
        'components': components,
        'managedPaths': sorted(plan.managed_paths),
        'replacements': replacements,
    }
    return selection.serialize(payload)


def _managed_authority(
    catalog: dict[str, selection.CatalogEntry],
) -> frozenset[str]:
    """Every path a legitimate lock may list as managed.

    A managed path is either a base directory or the projected target of a
    catalog source. Sources that would not validate are excluded, so a
    hand-built catalog cannot smuggle an escaping path into the authority.
    """
    targets = {
        f'.agents/{entry.source}'
        for entry in catalog.values()
        if selection.relative_path_violation(entry.source) is None
    }
    targets.update(f'.agents/{name}' for name in selection.BASE_DIRS)
    with contextlib.suppress(OSError, ValueError, TypeError, KeyError):
        targets.update(
            f'.agents/{src}'
            for rec in selection.load_component_migrations().values()
            if isinstance(src := rec.get('source'), str)
            and selection.relative_path_violation(src) is None
        )
    return frozenset(targets)


def _validate_managed_path_entry(
    entry: str, authority: frozenset[str]
) -> str | None:
    if entry.startswith('/') or '\\' in entry or ':' in entry:
        return f'{entry!r} is not a relative POSIX path'
    if entry != str(PurePosixPath(entry)):
        return f'{entry!r} is not a normalized path'
    parts = PurePosixPath(entry).parts
    if not parts or parts[0] != '.agents':
        return f'{entry!r} is not rooted at .agents'
    if '..' in parts:
        return f'{entry!r} contains a parent-directory segment'
    if len(parts) == 1:
        return f'{entry!r} is .agents itself'
    reserved = {
        f'.agents/{selection.MANIFEST_NAME}',
        f'.agents/{selection.LOCK_NAME}',
        f'.agents/{selection.STAGING_DIR_NAME}',
    }
    if entry in reserved:
        return f'{entry!r} names importer metadata or its staging directory'
    if entry not in authority:
        return f'{entry!r} matches no catalog source and no base directory'
    return None


def validate_managed_paths(
    entries: object, catalog: dict[str, selection.CatalogEntry]
) -> list[str]:
    """Validate every managed path of a lock being read.

    Returns the list of human-readable violations; empty means the entries
    may be used as deletion authority. The list must be sorted, every entry
    must be a normalized relative POSIX path strictly inside ``.agents``,
    and every entry must be derivable from the installed catalog — either a
    base directory or the projected target of a declared source — so a
    hand-edited lock cannot authorize the deletion of consumer state.
    """
    if not isinstance(entries, list):
        return ['managedPaths must be a list']
    errors: list[str] = []
    if (paths := [e for e in entries if isinstance(e, str)]) != sorted(paths):
        errors.append('managedPaths must be sorted')
    authority = _managed_authority(catalog)
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, str):
            errors.append(f'{entry!r} is not a string')
            continue
        violation = _validate_managed_path_entry(entry, authority)
        if violation is not None:
            errors.append(violation)
            continue
        if entry in seen:
            errors.append(f'{entry!r} appears more than once')
        seen.add(entry)
    return errors


def _sorted_violation(items: object, key_name: str, label: str) -> str | None:
    if not isinstance(items, list):
        return f'{label} must be a list'

    def key(item: object) -> str:
        return (
            str(item.get(key_name))
            if isinstance(item, dict) and item.get(key_name) is not None
            else ''
        )

    if items != sorted(items, key=key):
        return f'{label} must be sorted by {key_name}'
    return None


def read_lock(
    path: Path, catalog: dict[str, selection.CatalogEntry] | None = None
) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError as exc:
        raise selection.SelectionError(f'lock missing at {path}') from exc
    except json.JSONDecodeError as exc:
        raise selection.SelectionError(f'{path}: {exc}') from exc
    if not isinstance(payload, dict):
        raise selection.SelectionError(f'{path}: lock must be a JSON object')
    if catalog is None:
        catalog = selection.load_catalog()
    violations = validate_managed_paths(payload.get('managedPaths'), catalog)
    if violations:
        raise selection.SelectionError(
            f'{path}: invalid managedPaths: ' + '; '.join(violations)
        )
    for key_name, label in (
        ('id', 'components'),
        ('path', 'replacements'),
    ):
        violation = _sorted_violation(payload.get(label), key_name, label)
        if violation is not None:
            raise selection.SelectionError(f'{path}: {violation}')
    return payload
