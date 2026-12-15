"""Traceability between delta requirements, their scenarios and tasks.

``tasks.md`` opens with ``## 0. Traceability``: one row per requirement
listing all of its scenarios and the task ids that implement and test it.
"""

from __future__ import annotations

import re

from harness.handoff_documents import (
    ChangeDocs,
    Finding,
    finding,
    parse_requirements,
    parse_tasks,
    section_body,
)

TASK_ID_RE = re.compile(r'\b\d+\.\d+\b')
TRACEABILITY_RE = re.compile(r'^##\s+0\.\s+Traceability\s*$', re.I)


def _trace_rows(text: str) -> list[list[str]]:
    body = section_body(text, TRACEABILITY_RE)
    if body is None:
        return []
    rows: list[list[str]] = []
    for line in body.splitlines():
        if not line.strip().startswith('|'):
            continue
        cells = [cell.strip() for cell in line.strip().strip('|').split('|')]
        if len(cells) != 3 or all(set(cell) <= {'-', ':'} for cell in cells):
            continue
        if cells[0].lower() == 'requirement':
            continue
        rows.append(cells)
    return rows


def check_traceability(docs: ChangeDocs) -> list[Finding]:
    requirements = parse_requirements(docs)
    tasks, _ = parse_tasks(docs.tasks)
    rows = _trace_rows(docs.tasks)
    if not rows:
        return [
            finding(
                docs,
                'tasks.md',
                'traceability-missing',
                'Expected "## 0. Traceability" with Requirement | Scenarios | Tasks.',
            )
        ]
    findings: list[Finding] = []
    task_by_id = {task.task_id: task for task in tasks}
    requirement_by_name = {item.name: item for item in requirements}
    row_by_name = {row[0]: row for row in rows}
    findings = [
        finding(
            docs,
            'tasks.md',
            'traceability-unknown-requirement',
            f'Traceability cites unknown requirement {row[0]!r}.',
        )
        for row in rows
        if row[0] not in requirement_by_name
    ]
    duplicate_requirements = {
        row[0] for row in rows if sum(item[0] == row[0] for item in rows) > 1
    }
    findings.extend(
        finding(
            docs,
            'tasks.md',
            'traceability-duplicate-requirement',
            f'Traceability has duplicate rows for {name!r}.',
        )
        for name in sorted(duplicate_requirements)
    )
    for name, requirement in requirement_by_name.items():
        row = row_by_name.get(name)
        if row is None:
            findings.append(
                finding(
                    docs,
                    'tasks.md',
                    'requirement-untraced',
                    f'Requirement {name!r} has no traceability row.',
                )
            )
            continue
        scenario_cell, task_cell = row[1], row[2]
        actual_scenarios = {
            item.strip() for item in scenario_cell.split(';') if item.strip()
        }
        expected_scenarios = {
            scenario.name for scenario in requirement.scenarios
        }
        findings.extend(
            finding(
                docs,
                'tasks.md',
                'scenario-untraced',
                f'Scenario {scenario.name!r} is absent from its traceability row.',
            )
            for scenario in requirement.scenarios
            if scenario.name not in actual_scenarios
        )
        findings.extend(
            finding(
                docs,
                'tasks.md',
                'traceability-unknown-scenario',
                f'Traceability cites unknown scenario {scenario!r}.',
            )
            for scenario in sorted(actual_scenarios - expected_scenarios)
        )
        ids = TASK_ID_RE.findall(task_cell)
        unknown = [task_id for task_id in ids if task_id not in task_by_id]
        if unknown:
            findings.append(
                finding(
                    docs,
                    'tasks.md',
                    'traceability-unknown-task',
                    f'Traceability cites unknown task IDs: {", ".join(unknown)}.',
                )
            )
        mapped_kinds = {
            task_by_id[item].kind for item in ids if item in task_by_id
        }
        if not {'implementation', 'test'} <= mapped_kinds:
            findings.append(
                finding(
                    docs,
                    'tasks.md',
                    'traceability-incomplete',
                    f'Requirement {name!r} must map to [implementation] and [test] tasks.',
                )
            )
    return findings
