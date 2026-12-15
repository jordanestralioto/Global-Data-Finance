"""Strict parsing of the version-1 policy and baseline artifacts."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

from harness.max_lines.model import (
    INVENTORY_PATH,
    POLICY_NAME,
    BaselineEntry,
    ConfigError,
    Policy,
    Rule,
)
from harness.max_lines.registry import ACTIONS, LIMITS
from harness.max_lines.repository import read_artifact


def _int(value: object, name: str) -> int:
    if type(value) is not int:
        raise ConfigError(f'{name} must be an integer')
    return value


def load_policy(root: Path) -> Policy:
    data = read_artifact(root, POLICY_NAME)
    if data is None:
        return (), (), False
    return parse_policy_bytes(data)


def parse_policy_bytes(data: bytes) -> Policy:
    try:
        parsed = tomllib.loads(data.decode('utf-8'))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f'invalid policy: {exc}') from exc
    for key in set(parsed) - {
        'version',
        'source_extensions',
        'rules',
        'inventory',
    }:
        raise ConfigError(f'policy forbids key {key!r}')
    if _int(parsed.get('version'), 'policy version') != 1:
        raise ConfigError('policy must declare version = 1')
    raw = parsed.get('source_extensions', [])
    if not isinstance(raw, list) or not all(
        isinstance(item, str) for item in raw
    ):
        raise ConfigError('source_extensions must be a list of strings')
    extensions: list[str] = []
    for ext in raw:
        if not ext.startswith('.') or len(ext) < 2 or ext != ext.lower():
            raise ConfigError(f'invalid source extension {ext!r}')
        if ext in extensions:
            raise ConfigError(f'duplicate source extension {ext!r}')
        extensions.append(ext)
    rules = tuple(_parse_rule(item) for item in parsed.get('rules', []))
    inventory = parsed.get('inventory')
    enforce = False
    if inventory is not None:
        if not isinstance(inventory, dict):
            raise ConfigError('inventory must be a table')
        for key in set(inventory) - {'path', 'enforce'}:
            raise ConfigError(f'inventory forbids key {key!r}')
        if inventory.get('path') != INVENTORY_PATH:
            raise ConfigError(f'inventory path must be {INVENTORY_PATH!r}')
        enforce = inventory.get('enforce', False)
        if not isinstance(enforce, bool):
            raise ConfigError('inventory enforce must be a boolean')
    return (
        tuple(extensions),
        rules,
        enforce,
    )


def _parse_rule(value: object) -> Rule:
    if not isinstance(value, dict):
        raise ConfigError('rules must be tables')
    for key in set(value) - {'pattern', 'classification', 'reason'}:
        raise ConfigError(f'rule forbids key {key!r}')
    pattern = value.get('pattern')
    if not isinstance(pattern, str):
        raise ConfigError('rule pattern must be a string')
    if (
        '\\' in pattern
        or pattern.startswith('/')
        or '[' in pattern
        or '{' in pattern
        or '..' in pattern.split('/')
        or '' in pattern.split('/')
    ):
        raise ConfigError(f'invalid policy pattern {pattern!r}')
    cls = value.get('classification')
    if cls not in ('production', 'test', 'documentation', 'skip'):
        raise ConfigError(f'rule for {pattern} has an unknown classification')
    reason = value.get('reason')
    if cls == 'skip':
        if not isinstance(reason, str) or not reason.strip():
            raise ConfigError(f'skip rule for {pattern} requires a reason')
        return pattern, cls, reason
    if reason is not None:
        raise ConfigError(f'rule for {pattern} must not carry a reason')
    return pattern, cls, None


def parse_baseline(data: bytes) -> list[BaselineEntry]:
    try:
        obj = json.loads(data.decode('utf-8'))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ConfigError(f'invalid baseline JSON: {exc}') from exc
    if not isinstance(obj, dict) or set(obj) != {'version', 'entries'}:
        raise ConfigError('baseline must contain only version and entries')
    if _int(obj['version'], 'baseline version') != 1:
        raise ConfigError('baseline must declare version 1')
    raw = obj['entries']
    if not isinstance(raw, list):
        raise ConfigError('baseline entries must be a list')
    entries: list[BaselineEntry] = []
    for item in raw:
        if not isinstance(item, dict) or set(item) != {
            'path',
            'classification',
            'limit',
            'cap',
            'action',
        }:
            raise ConfigError(
                'baseline entry must hold path, classification, limit, cap, action'
            )
        path = item['path']
        cls = item['classification']
        if not isinstance(path, str) or cls not in LIMITS:
            raise ConfigError(f'baseline entry {path!r} has an invalid class')
        limit = _int(item['limit'], f'limit for {path}')
        cap = _int(item['cap'], f'cap for {path}')
        if (
            limit != LIMITS[cls]
            or cap <= limit
            or item['action'] != ACTIONS[cls]
        ):
            raise ConfigError(
                f'baseline entry {path!r} has wrong limit, cap, or action'
            )
        entries.append(BaselineEntry(path, cls, limit, cap, ACTIONS[cls]))
    paths = [entry.path for entry in entries]
    if paths != sorted(paths) or len(set(paths)) != len(paths):
        raise ConfigError('baseline entries must be unique and sorted by path')
    return entries
