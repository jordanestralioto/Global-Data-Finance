"""Calculate canonical SHA-256 hashes for unified Git patches."""

from __future__ import annotations

import hashlib


def file_patch_hashes(diff_text: str) -> dict[str, str]:
    """Return hashes for complete raw unified patches by file."""
    chunks: list[str] = []
    current: list[str] = []
    for line in diff_text.splitlines(keepends=True):
        if line.startswith('diff --git '):
            if current:
                chunks.append(''.join(current))
            current = [line]
        elif current:
            current.append(line)
    if current:
        chunks.append(''.join(current))
    if not chunks and diff_text:
        chunks = [diff_text]

    hashes: dict[str, str] = {}
    for chunk in chunks:
        file_path = _patch_file_path(chunk)
        if file_path is not None:
            hashes[file_path] = hashlib.sha256(
                chunk.encode('utf-8')
            ).hexdigest()
    return hashes


def _patch_file_path(chunk: str) -> str | None:
    """Extract the post-change path, retaining deletion paths when needed."""
    for line in chunk.splitlines():
        if line.startswith('+++ b/'):
            return line[6:]
    for line in chunk.splitlines():
        if line.startswith('--- a/'):
            return line[6:]
    return None


def required_patch_hashes(
    hashes: dict[str, str],
    base_hashes: dict[str, str] | None,
    base_reduced_paths: set[str] | None,
) -> dict[str, str]:
    """Return the patch hash each assertion-reduction entry must carry.

    Later commits and the ranged CI check inspect the cumulative diff since
    the base tag, so a file reduced there stays bound to that patch even when
    the inspected commit reduces it again.
    """
    if not base_hashes or not base_reduced_paths:
        return dict(hashes)
    return hashes | {
        path: base_hashes[path]
        for path in base_reduced_paths
        if path in base_hashes
    }
