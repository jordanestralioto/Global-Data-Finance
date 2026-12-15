"""Component catalog, resolution and hashing.

This module is the reasoning core of the importer. It loads the shipped
catalog, the review owner and the component migrations, resolves the
transitive closure of declared ``requires`` edges, and hashes component
content exactly as design decision D14 specifies. Reading the consumer
manifest lives in ``harness/selection_manifest``; producing and validating
the lock lives in ``harness/selection_lock``.

It never writes a file, never runs a subprocess, never prints, and never
inspects ``.agents``. ``harness/projection`` writes the lock bytes the
importer produces, and the plan it produces is the only way destination
facts reach the lock document.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from harness.paths import HARNESS_ROOT

MANIFEST_NAME = 'harness.json'
LOCK_NAME = 'harness.lock.json'
STAGING_DIR_NAME = '.harness-staging'

BASE_DIRS = frozenset({'harness'})
_SERIALIZE_KWARGS: dict[str, Any] = {
    'indent': 2,
    'sort_keys': True,
    'ensure_ascii': False,
}


class SelectionError(Exception):
    """The manifest, catalog or lock cannot be resolved; nothing publishes."""


def load_review_owner(path: Path | None = None) -> str | None:
    """Load the sole source of truth for the review-unit owner.

    The owner is either one live ``skills/<name>`` component or ``null`` when
    the review unit is retired.  A caller may provide a path so projected and
    fixture harnesses never depend on this module's installation root.
    """
    if path is None:
        path = HARNESS_ROOT / 'harness' / 'review-owner.json'
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError as exc:
        raise SelectionError(f'review owner missing at {path}') from exc
    except json.JSONDecodeError as exc:
        raise SelectionError(f'{path}: {exc}') from exc

    if not isinstance(payload, dict):
        raise SelectionError(f'{path}: review owner must be a JSON object')
    if set(payload) != {'schemaVersion', 'owner'}:
        raise SelectionError(
            f'{path}: review owner must contain only "schemaVersion" and '
            '"owner"'
        )
    if (
        type(payload.get('schemaVersion')) is not int
        or payload['schemaVersion'] != 1
    ):
        raise SelectionError(f'{path}: "schemaVersion" must be 1')

    owner = payload.get('owner')
    if owner is None:
        return None
    if not isinstance(owner, str):
        raise SelectionError(f'{path}: "owner" must be a skill id or null')
    owner_path = PurePosixPath(owner)
    if (
        owner != str(owner_path)
        or owner_path.parts[:1] != ('skills',)
        or len(owner_path.parts) != 2
        or owner_path.parts[1] in ('', '.', '..')
        or '\\' in owner
        or ':' in owner
    ):
        raise SelectionError(
            f'{path}: "owner" must be a normalized skills/<name> id'
        )
    return owner


def review_owner_name(owner: str) -> str:
    """Return the bare name for a validated live review owner."""
    return owner.split('/', 1)[1]


def load_component_migrations(
    path: Path | None = None,
) -> dict[str, dict[str, Any]]:
    """Load the optional component migrations file."""
    if path is None:
        path = HARNESS_ROOT / 'harness' / 'component-migrations.json'
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
    except json.JSONDecodeError as exc:
        raise SelectionError(f'{path}: {exc}') from exc
    if not isinstance(payload, dict):
        raise SelectionError(
            f'{path}: component migrations must be a JSON object'
        )
    if payload.get('schemaVersion') != 1:
        raise SelectionError(f'{path}: "schemaVersion" must be 1')
    migrations = payload.get('migrations')
    if not isinstance(migrations, list):
        raise SelectionError(f'{path}: "migrations" must be a list')
    records: dict[str, dict[str, Any]] = {}
    for item in migrations:
        if not isinstance(item, dict):
            raise SelectionError(f'{path}: migration entry must be an object')
        if not isinstance(comp_id := item.get('componentId'), str):
            raise SelectionError(
                f'{path}: migration entry missing "componentId"'
            )
        records[comp_id] = item
    return records


@dataclass(frozen=True)
class CatalogEntry:
    id: str
    source: str
    requires: tuple[str, ...]
    has_scripts: bool


@dataclass(frozen=True)
class Manifest:
    version: str
    selection: frozenset[str]


@dataclass(frozen=True)
class Component:
    id: str
    source_ref: str
    source: Path
    requires: tuple[str, ...]
    has_scripts: bool
    selected_by: str
    hash: str

    @property
    def target_relative(self) -> str:
        return f'.agents/{self.source_ref}'


@dataclass(frozen=True)
class Resolution:
    components: tuple[Component, ...]


def serialize(payload: dict[str, Any]) -> bytes:
    """Serialize a JSON document exactly as D14 fixes the format."""
    return (json.dumps(payload, **_SERIALIZE_KWARGS) + '\n').encode('utf-8')


def relative_path_violation(value: str) -> str | None:
    """Reject absolute, non-POSIX, non-normalized or escaping paths."""
    if not value or value != str(PurePosixPath(value)):
        return f'{value!r} is not a normalized relative POSIX path'
    if value.startswith('/') or '\\' in value or ':' in value:
        return f'{value!r} is not a relative POSIX path'
    parts = PurePosixPath(value).parts
    if not parts:
        return f'{value!r} has no path segment; it must name content'
    if '..' in parts:
        return f'{value!r} contains a parent-directory segment'
    return None


def load_catalog(path: Path | None = None) -> dict[str, CatalogEntry]:
    if path is None:
        path = HARNESS_ROOT / 'harness' / 'components.json'
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError as exc:
        raise SelectionError(f'component catalog missing at {path}') from exc
    except json.JSONDecodeError as exc:
        raise SelectionError(f'{path}: {exc}') from exc
    raw_components = (
        payload.get('components') if isinstance(payload, dict) else None
    )
    if not isinstance(raw_components, dict):
        raise SelectionError(f'{path}: "components" must be an object')
    entries: dict[str, CatalogEntry] = {}
    for component_id, raw in raw_components.items():
        if not isinstance(raw, dict):
            raise SelectionError(
                f'{path}: entry {component_id} must be an object'
            )
        if not isinstance(source := raw.get('source'), str) or not source:
            raise SelectionError(f'{path}: entry {component_id} has no source')
        if (violation := relative_path_violation(source)) is not None:
            raise SelectionError(
                f'{path}: entry {component_id} source {violation}'
            )
        requires = raw.get('requires', [])
        if not isinstance(requires, list) or not all(
            isinstance(item, str) for item in requires
        ):
            raise SelectionError(
                f'{path}: entry {component_id} "requires" must be a list'
            )
        entries[str(component_id)] = CatalogEntry(
            id=str(component_id),
            source=source,
            requires=tuple(requires),
            has_scripts=bool(raw.get('hasScripts')),
        )
    return entries


def component_hash(source: Path) -> str:
    """Hash a component exactly as D14 specifies.

    Walk the source recursively, skip ``__pycache__`` directories and
    ``.pyc`` files, hash each remaining file, sort the ``(relative path,
    file hash)`` pairs by the UTF-8 bytes of the path, join them as one
    line of path and one line of hash per pair, and hash the result.
    """
    pairs: list[tuple[str, str]] = []
    if source.is_file():
        files = [source]
        root = source.parent
    else:
        files = sorted(path for path in source.rglob('*') if path.is_file())
        root = source
    for path in files:
        if '__pycache__' in path.parts or path.suffix == '.pyc':
            continue
        relative = path.relative_to(root).as_posix()
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        pairs.append((relative, digest))
    pairs.sort(key=lambda pair: pair[0].encode('utf-8'))
    joined = ''.join(f'{relative}\n{digest}\n' for relative, digest in pairs)
    return 'sha256:' + hashlib.sha256(joined.encode('utf-8')).hexdigest()


def resolve(
    manifest: Manifest, catalog: dict[str, CatalogEntry]
) -> Resolution:
    resolved: set[str] = set()
    pending = sorted(manifest.selection)
    while pending:
        component_id = pending.pop()
        if component_id in resolved:
            continue
        entry = catalog.get(component_id)
        if entry is None:
            raise SelectionError(f'unknown component {component_id}')
        resolved.add(component_id)
        for required in entry.requires:
            if required not in catalog:
                raise SelectionError(
                    f'{component_id}: requires unknown component {required}'
                )
            if required not in resolved:
                pending.append(required)

    components: list[Component] = []
    for component_id in sorted(resolved):
        entry = catalog[component_id]
        if component_id in manifest.selection:
            selected_by = 'manifest'
        else:
            requiring = sorted(
                parent
                for parent in resolved
                if component_id in catalog[parent].requires
            )
            selected_by = f'dependency:{requiring[0]}'
        violation = relative_path_violation(entry.source)
        if violation is not None:
            raise SelectionError(f'{component_id}: source {violation}')
        source = HARNESS_ROOT / entry.source
        if not source.exists():
            raise SelectionError(
                f'{component_id}: source {entry.source} does not exist'
            )
        components.append(
            Component(
                id=component_id,
                source_ref=entry.source,
                source=source,
                requires=entry.requires,
                has_scripts=entry.has_scripts,
                selected_by=selected_by,
                hash=component_hash(source),
            )
        )
    return Resolution(components=tuple(components))
