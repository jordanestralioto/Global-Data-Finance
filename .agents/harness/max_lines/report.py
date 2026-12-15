"""Deterministic reports: the generated inventory and text or JSON output."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence

from harness.max_lines.model import (
    INVENTORY_TITLE,
    RECORD_KEYS,
    BaselineEntry,
    Outcome,
    Record,
)
from harness.max_lines.registry import ACTIONS


def render_inventory(
    records: list[Record], entries: dict[str, BaselineEntry]
) -> str:
    lines = [INVENTORY_TITLE]
    _section(
        lines,
        '## Blocking violations',
        [r for r in records if r.status == 'violation'],
        lambda r: (
            f'- `{r.path}` — {r.classification}, {r.line_count}/{r.limit} — action: {ACTIONS[r.classification]}'
        ),
    )
    _section(
        lines,
        '## Baseline debt',
        [r for r in records if r.status == 'baseline'],
        lambda r: (
            f'- `{r.path}` — {r.classification}, {r.line_count}/{r.limit} (cap {entries[r.path].cap}) — action: {ACTIONS[r.classification]}'
        ),
    )
    _section(
        lines,
        '## Explicit policy skips',
        [r for r in records if r.status == 'skip' and r.policy_skip],
        lambda r: f'- `{r.path}` — {r.skip_reason}',
    )
    hard = [r for r in records if r.status == 'skip' and not r.policy_skip]
    reasons: dict[str, int] = {}
    for record in hard:
        key = record.skip_reason or 'unknown'
        reasons[key] = reasons.get(key, 0) + 1
    _section(
        lines,
        '## Hard skips',
        sorted(reasons),
        lambda reason: f'- {reason}: {reasons[reason]}',
    )
    return '\n'.join(lines) + '\n'


def _section[SectionItem](
    lines: list[str],
    heading: str,
    items: Sequence[SectionItem],
    render: Callable[[SectionItem], str],
) -> None:
    lines.append(heading)
    if items:
        lines.extend(render(item) for item in items)
    else:
        lines.append('None')


def render_report(fmt: str, outcome: Outcome, code: int) -> str:
    if fmt == 'text':
        rows: list[str] = []
        for record in outcome.records:
            count = (
                '-' if record.line_count is None else str(record.line_count)
            )
            limit = (
                record.limit
                if record.limit is not None
                else record.skip_reason or '-'
            )
            rows.append(
                '\t'.join(
                    (
                        record.status,
                        record.classification,
                        count,
                        str(limit),
                        record.path,
                    )
                )
            )
        return '\n'.join(rows)
    records = [
        {key: getattr(record, key) for key in RECORD_KEYS}
        for record in outcome.records
    ]
    summary = {
        'total': len(outcome.records),
        'pass': sum(r.status == 'pass' for r in outcome.records),
        'baseline': sum(r.status == 'baseline' for r in outcome.records),
        'violation': sum(r.status == 'violation' for r in outcome.records),
        'skip': sum(r.status == 'skip' for r in outcome.records),
        'unclassified': sum(
            r.status == 'unclassified' for r in outcome.records
        ),
        'violations': outcome.violations,
    }
    return json.dumps(
        {
            'schema_version': 1,
            'records': records,
            'summary': summary,
            'errors': outcome.errors,
            'exit_code': code,
        },
        indent=2,
        ensure_ascii=False,
    )
