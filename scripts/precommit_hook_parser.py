"""Pure-stdlib parser for local hook blocks in ``.pre-commit-config.yaml``."""

from __future__ import annotations

import re
import shlex
from collections.abc import Sequence
from dataclasses import dataclass


class HookParseError(RuntimeError):
    """Raised when a required hook definition cannot be parsed."""


@dataclass(frozen=True)
class HookDefinition:
    """Parsed fields of one local pre-commit hook block."""

    hook_id: str
    entry_tokens: tuple[str, ...]
    args_tokens: tuple[str, ...]
    stages: tuple[str, ...]
    always_run: bool
    pass_filenames: bool

    def all_tokens(self) -> tuple[str, ...]:
        """Return full effective argv tokens (entry followed by args)."""
        return (*self.entry_tokens, *self.args_tokens)

    def to_snapshot(self) -> dict[str, object]:
        """Serialize hook metadata for deterministic snapshot output."""
        return {
            'always_run': self.always_run,
            'args': list(self.args_tokens),
            'entry': list(self.entry_tokens),
            'pass_filenames': self.pass_filenames,
            'stages': list(self.stages),
        }


def _extract_hook_block(content: str, hook_id: str) -> str:
    """Extract one hook YAML block by exact ``id``."""
    pattern = (
        rf'(?ms)^[ ]+- id: {re.escape(hook_id)}\n'
        r'.*?(?=^[ ]+- id: |^[ ]*- repo: |\Z)'
    )
    match = re.search(pattern, content)
    if match is None:
        raise HookParseError(
            f'missing required hook {hook_id!r} in .pre-commit-config.yaml'
        )
    return match.group(0)


def _unquote(value: str) -> str:
    """Strip matching surrounding single or double YAML quotes."""
    stripped = value.strip()
    if (
        len(stripped) >= 2
        and stripped[0] == stripped[-1]
        and stripped[0] in {"'", '"'}
    ):
        return stripped[1:-1]
    return stripped


def _parse_inline_list(raw: str) -> list[str]:
    """Parse a simple inline YAML list like ``[pre-commit, pre-push]``."""
    inner = raw.strip()
    if not (inner.startswith('[') and inner.endswith(']')):
        raise HookParseError(f'expected inline YAML list, got {raw!r}')
    body = inner[1:-1].strip()
    if not body:
        return []
    return [_unquote(part) for part in body.split(',')]


def _collect_folded_lines(
    lines: Sequence[str], start_index: int, key_indent: int
) -> tuple[str, int]:
    """Read a YAML folded scalar (``>`` / ``>-``) block."""
    collected: list[str] = []
    index = start_index
    while index < len(lines):
        raw = lines[index]
        stripped = raw.strip()
        if not stripped:
            index += 1
            continue
        indent = len(raw) - len(raw.lstrip(' '))
        if indent <= key_indent:
            break
        collected.append(stripped)
        index += 1
    return ' '.join(collected), index


def _collect_block_list(
    lines: Sequence[str], start_index: int, key_indent: int
) -> tuple[list[str], int]:
    """Read a YAML block sequence of scalar string items."""
    items: list[str] = []
    index = start_index
    while index < len(lines):
        raw = lines[index]
        stripped = raw.strip()
        if not stripped or stripped.startswith('#'):
            index += 1
            continue
        indent = len(raw) - len(raw.lstrip(' '))
        if indent <= key_indent or not stripped.startswith('- '):
            break
        items.append(_unquote(stripped[2:]))
        index += 1
    return items, index


def _parse_bool(raw: str, key: str, hook_id: str) -> bool:
    """Parse a YAML boolean scalar strictly."""
    lowered = raw.strip().lower()
    if lowered == 'true':
        return True
    if lowered == 'false':
        return False
    raise HookParseError(f'invalid boolean for {hook_id}.{key}: {raw!r}')


def _read_hook_fields(block: str) -> dict[str, str | list[str]]:
    """Parse key/value pairs of one hook YAML block."""
    lines = block.splitlines()[1:]
    fields: dict[str, str | list[str]] = {}
    index = 0
    while index < len(lines):
        raw = lines[index]
        stripped = raw.strip()
        if not stripped or stripped.startswith('#') or ':' not in stripped:
            index += 1
            continue
        key_indent = len(raw) - len(raw.lstrip(' '))
        key, _, rest = stripped.partition(':')
        value = rest.strip()
        if value in {'>', '>-', '|', '|-'}:
            folded, index = _collect_folded_lines(lines, index + 1, key_indent)
            fields[key] = folded
            continue
        if not value:
            seq, index = _collect_block_list(lines, index + 1, key_indent)
            fields[key] = seq
            continue
        fields[key] = value
        index += 1
    return fields


def _to_list_field(
    raw: str | list[str] | None, *, default: Sequence[str]
) -> tuple[str, ...]:
    """Normalize an inline or block YAML list field to a tuple of strings."""
    if raw is None:
        return tuple(default)
    if isinstance(raw, list):
        return tuple(raw)
    return tuple(_parse_inline_list(raw))


def parse_hook(content: str, hook_id: str) -> HookDefinition:
    """Parse one hook's entry, args, stages, and execution flags."""
    fields = _read_hook_fields(_extract_hook_block(content, hook_id))
    entry_raw = fields.get('entry')
    if not isinstance(entry_raw, str) or not entry_raw.strip():
        raise HookParseError(f'hook {hook_id!r} missing entry')
    try:
        entry_tokens = tuple(shlex.split(_unquote(entry_raw)))
    except ValueError as err:
        raise HookParseError(
            f'invalid shell syntax in {hook_id}.entry: {err}'
        ) from err
    args_tokens = _to_list_field(fields.get('args'), default=())
    stages = _to_list_field(fields.get('stages'), default=('pre-commit',))
    always_raw = fields.get('always_run', 'false')
    pass_raw = fields.get('pass_filenames', 'true')
    if not isinstance(always_raw, str) or not isinstance(pass_raw, str):
        raise HookParseError(f'invalid flags in hook {hook_id!r}')
    return HookDefinition(
        hook_id=hook_id,
        entry_tokens=entry_tokens,
        args_tokens=args_tokens,
        stages=stages,
        always_run=_parse_bool(always_raw, 'always_run', hook_id),
        pass_filenames=_parse_bool(pass_raw, 'pass_filenames', hook_id),
    )


def script_argv(hook: HookDefinition, script_rel: str) -> list[str]:
    """Return CLI arguments passed after ``script_rel`` in a hook command."""
    tokens = list(hook.all_tokens())
    if script_rel not in tokens:
        raise HookParseError(
            f'hook {hook.hook_id!r} does not invoke {script_rel!r}'
        )
    index = tokens.index(script_rel)
    return tokens[index + 1 :]
