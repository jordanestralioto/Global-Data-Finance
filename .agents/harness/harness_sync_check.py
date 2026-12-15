"""Drift detection behind ``harness-sync --check``.

The check compares a committed lock with the composition the installed
distribution resolves today and with the projection on disk. It returns
every difference as a human-readable line and never writes, prints or
repairs anything: reporting and the exit status belong to the command.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from harness import (
    mirror_paths,
    projection,
    projection_modes,
    selection,
    selection_lock,
)


def _lock_summary(old: dict[str, Any], new: bytes) -> list[str]:
    differences: list[str] = []
    raw_old_components = old.get('components')
    old_components = (
        raw_old_components if isinstance(raw_old_components, list) else []
    )
    new_payload = json.loads(new.decode('utf-8'))
    new_components = new_payload.get('components')
    if old_components != new_components:
        old_ids = {str(item['id']) for item in old_components}
        new_ids = {str(item['id']) for item in new_components}
        differences.extend(
            f'added component {component_id}'
            for component_id in sorted(new_ids - old_ids)
        )
        differences.extend(
            f'removed component {component_id}'
            for component_id in sorted(old_ids - new_ids)
        )
        differences.extend(
            f'changed component {component_id}'
            for component_id in sorted(old_ids & new_ids)
            if _entry(old_components, component_id)
            != _entry(new_components, component_id)
        )
    if old.get('managedPaths') != new_payload.get('managedPaths'):
        differences.append('managedPaths differ')
    if old.get('replacements') != new_payload.get('replacements'):
        differences.append('replacements differ')
    return differences


def _entry(
    components: list[dict[str, Any]], component_id: str
) -> dict[str, Any]:
    return next(item for item in components if item.get('id') == component_id)


def _base_targets() -> set[str]:
    return {f'.agents/{name}' for name in projection.BASE_DIRS}


def base_content_drift_messages(repo_root: Path) -> list[str]:
    """Compare base directories, which have no component hash in the lock."""
    differences: list[str] = []
    for target in sorted(_base_targets()):
        destination = repo_root / target
        source = projection.HARNESS_ROOT / destination.name
        try:
            mirror_paths.inspect(repo_root, destination)
            if not destination.is_dir():
                continue  # Missing paths are reported by the mode check.
            if any(path.is_symlink() for path in destination.rglob('*')):
                differences.append(f'{target} contains a symbolic link')
                continue
            if selection.component_hash(source) != selection.component_hash(
                destination
            ):
                differences.append(
                    f'{target} content drifted from the installed harness'
                )
        except (mirror_paths.UnsafePath, OSError) as exc:
            differences.append(f'cannot compare {target}: {exc}')
    return differences


def _component_targets(
    components: list[dict[str, Any]],
) -> dict[str, str]:
    return {
        str(item['id']): f'.agents/{_catalog_lookup(str(item["id"])).source}'
        for item in components
    }


def _catalog_lookup(component_id: str) -> selection.CatalogEntry:
    catalog = selection.load_catalog()
    entry = catalog.get(component_id)
    if entry is None:
        raise selection.SelectionError(f'unknown component {component_id}')
    return entry


def _managed_path_differences(payload: dict[str, Any]) -> list[str]:
    managed_raw = payload.get('managedPaths')
    managed = set(managed_raw) if isinstance(managed_raw, list) else set()
    components_raw = payload.get('components')
    components = components_raw if isinstance(components_raw, list) else []
    component_targets = _component_targets(components)
    known_targets = set(component_targets.values())
    differences = [
        f'{target} is managed but no lock component produces it'
        for target in sorted(managed - _base_targets() - known_targets)
    ]
    differences.extend(
        f'{component_id} has a lock entry but {target} is not managed'
        for component_id, target in sorted(component_targets.items())
        if target not in managed
    )
    return differences


def _content_differences(
    payload: dict[str, Any],
    resolution: selection.Resolution,
    plan: projection.Plan,
) -> list[str]:
    components_raw = payload.get('components')
    components = components_raw if isinstance(components_raw, list) else []
    recorded = {str(item['id']): item for item in components}
    differences: list[str] = []
    for component in resolution.components:
        disk_path = plan.repo_root / component.target_relative
        lock_entry = recorded.get(component.id)
        if lock_entry is None:
            differences.append(
                f'{component.id} is resolved but absent from the lock'
            )
            continue
        if not disk_path.exists():
            differences.append(
                f'{component.id}: {component.target_relative} is missing '
                'from the projection'
            )
            continue
        recomputed = selection.component_hash(disk_path)
        if recomputed != lock_entry.get('hash'):
            differences.append(
                f'{component.id}: {component.target_relative} drifted; '
                f'recorded {lock_entry.get("hash")}, recomputed {recomputed}'
            )
    return differences


def lock_differences(
    manifest: selection.Manifest,
    resolution: selection.Resolution,
    plan: projection.Plan,
    lock_path: Path,
) -> list[str]:
    """Return every way the lock and projection diverge from the resolution.

    An empty list means the committed lock, the managed paths, the
    executable modes and the projected bytes all match what the installed
    distribution resolves for ``manifest``.
    """
    payload = selection_lock.read_lock(lock_path)
    differences: list[str] = []

    new_bytes = selection_lock.build_lock(resolution, manifest.version, plan)
    if lock_path.read_bytes() != new_bytes:
        differences.append('the lock differs from the resolved composition')
        differences.extend(_lock_summary(payload, new_bytes))

    differences.extend(_managed_path_differences(payload))
    differences.extend(
        projection_modes.executable_mode_drift_messages(
            resolution, plan.repo_root
        )
    )
    differences.extend(base_content_drift_messages(plan.repo_root))
    differences.extend(_content_differences(payload, resolution, plan))
    return differences
