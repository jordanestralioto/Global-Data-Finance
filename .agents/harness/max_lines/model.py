"""Artifacts, records and errors shared by every max-lines module."""

from __future__ import annotations

from dataclasses import dataclass, field

POLICY_NAME = '.max-lines.toml'
BASELINE_NAME = '.max-lines-baseline.json'
INVENTORY_PATH = 'docs/large-files-inventory.md'
INVENTORY_TITLE = '# Large Files Inventory'
SCANNER_PATH = 'scripts/check-max-lines.py'

RECORD_KEYS = (
    'path',
    'classification',
    'line_count',
    'limit',
    'skip_reason',
    'status',
)

Rule = tuple[str, str, str | None]
Policy = tuple[tuple[str, ...], tuple[Rule, ...], bool]
LEGACY_SELF_HOSTING_RULE: Rule = (
    SCANNER_PATH,
    'skip',
    'self-hosting gate implementation',
)


class ConfigError(Exception):
    """Fatal discovery, command, or policy error (exit code 2)."""


@dataclass
class BaselineEntry:
    path: str
    classification: str
    limit: int
    cap: int
    action: str


@dataclass
class Record:
    path: str
    classification: str
    line_count: int | None
    limit: int | None
    skip_reason: str | None
    status: str
    policy_skip: bool = False


@dataclass
class Outcome:
    records: list[Record] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    violations: list[str] = field(default_factory=list)
    evaluated: dict[str, tuple[str, int]] = field(default_factory=dict)
