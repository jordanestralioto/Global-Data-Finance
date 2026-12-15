"""Change documents of the readiness gate and their parsed structure.

A spec-driven change holds ``proposal.md``, ``design.md``, ``tasks.md`` and
delta specs under ``specs/<capability>/spec.md``. This module loads them,
parses requirements, scenarios, tasks and design decisions, and builds the
findings every check reports.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from harness import handoff_config
from harness.handoff_decision_titles import DECISION_RE

HEADING_RE = re.compile(r'^(#{2,4})\s+(.+)$')
REQUIREMENT_RE = re.compile(r'^###\s+Requirement:\s*(.+?)\s*$')
SCENARIO_RE = re.compile(r'^####\s+Scenario:\s*(.+?)\s*$')
SCENARIO_KIND_RE = re.compile(
    r'^\[(happy|negative|boundary)\]\s+(.+)$', re.IGNORECASE
)
SCENARIO_NA_RE = re.compile(
    r'^-\s+\[(happy|negative|boundary)\]\s+N/A:\s+(.{10,})$', re.I
)
TASK_RE = re.compile(
    r'^- \[([ xX])\] (\d+)\.(\d+)\s+'
    r'\[(prerequisite|implementation|test|validation)\]\s+(.+)$',
    re.I,
)
GROUP_RE = re.compile(r'^##\s+(\d+)\.\s+(.+)$')
FENCE_RE = re.compile(r'^\s*```')
PATH_RE = re.compile(
    r'(?:'
    + '|'.join(re.escape(root) for root in handoff_config.SOURCE_ROOTS)
    + r')'
    r'/[A-Za-z0-9_.\-/]+(?:\.[A-Za-z0-9_-]+)?'
)


@dataclass(frozen=True)
class Finding:
    level: str
    change: str
    location: str
    code: str
    message: str


@dataclass
class ChangeDocs:
    name: str
    root: Path
    proposal: str
    design: str
    tasks: str
    specs: dict[Path, str]

    @property
    def exempt_reason(self) -> str | None:
        exemptions = handoff_config.CONFIG.get('legacyExemptions', {})
        if not isinstance(exemptions, dict):
            return None
        entry = exemptions.get(self.name)
        if not isinstance(entry, dict):
            return None
        reason = entry.get('reason')
        remove_when = entry.get('removeWhen')
        if not all(
            isinstance(item, str) and item.strip()
            for item in (reason, remove_when)
        ):
            return None
        return f'{reason} Removal trigger: {remove_when}'


@dataclass(frozen=True)
class Scenario:
    name: str
    kind: str
    body: str
    line: int


@dataclass(frozen=True)
class Requirement:
    name: str
    body: str
    line: int
    scenarios: tuple[Scenario, ...]
    na_kinds: frozenset[str]
    path: str

    def at(self, line: int | None = None) -> str:
        """Location of this requirement, or of a line inside it."""
        return f'{self.path}:{self.line if line is None else line}'


@dataclass(frozen=True)
class Task:
    task_id: str
    group: int
    done: bool
    kind: str
    body: str
    line: int


def read_text(path: Path) -> str:
    return path.read_text(encoding='utf-8') if path.is_file() else ''


def load_change(root: Path) -> ChangeDocs:
    return ChangeDocs(
        name=root.name,
        root=root,
        proposal=read_text(root / 'proposal.md'),
        design=read_text(root / 'design.md'),
        tasks=read_text(root / 'tasks.md'),
        specs={
            path: read_text(path)
            for path in sorted(root.glob('specs/*/spec.md'))
        },
    )


def strip_fences(text: str) -> str:
    output: list[str] = []
    inside = False
    for line in text.splitlines():
        if FENCE_RE.match(line):
            inside = not inside
            output.append('')
        else:
            output.append('' if inside else line)
    return '\n'.join(output)


def section_body(text: str, pattern: re.Pattern[str]) -> str | None:
    lines = text.splitlines()
    start: int | None = None
    level = 0
    for index, line in enumerate(lines):
        if start is None and pattern.match(line):
            start = index + 1
            level = len(line) - len(line.lstrip('#'))
            continue
        match = HEADING_RE.match(line)
        if start is not None and match and len(match.group(1)) <= level:
            return '\n'.join(lines[start:index])
    return None if start is None else '\n'.join(lines[start:])


def parse_tasks(text: str) -> tuple[list[Task], list[int]]:
    tasks: list[Task] = []
    groups: list[int] = []
    current: Task | None = None
    continuation: list[str] = []

    def flush() -> None:
        nonlocal current, continuation
        if current:
            tasks.append(
                Task(
                    current.task_id,
                    current.group,
                    current.done,
                    current.kind,
                    ' '.join([current.body, *continuation]).strip(),
                    current.line,
                )
            )
        current, continuation = None, []

    for number, raw in enumerate(text.splitlines(), 1):
        if match := GROUP_RE.match(raw):
            flush()
            groups.append(int(match.group(1)))
        elif match := TASK_RE.match(raw):
            flush()
            current = Task(
                f'{match.group(2)}.{match.group(3)}',
                int(match.group(2)),
                match.group(1).lower() == 'x',
                match.group(4).lower(),
                match.group(5).strip(),
                number,
            )
        elif current and raw.startswith(('  ', '\t')) and raw.strip():
            continuation.append(raw.strip())
        elif raw.strip():
            flush()
    flush()
    return tasks, groups


def parse_requirements(docs: ChangeDocs) -> list[Requirement]:
    result: list[Requirement] = []
    for path, text in docs.specs.items():
        relative = str(path.relative_to(docs.root))
        lines = text.splitlines()
        starts = [
            (index, match.group(1))
            for index, line in enumerate(lines)
            if (match := REQUIREMENT_RE.match(line))
        ]
        for position, (start, name) in enumerate(starts):
            end = (
                starts[position + 1][0]
                if position + 1 < len(starts)
                else len(lines)
            )
            body_lines = lines[start + 1 : end]
            scenario_starts = [
                (index, match.group(1))
                for index, line in enumerate(body_lines)
                if (match := SCENARIO_RE.match(line))
            ]
            scenarios: list[Scenario] = []
            for scenario_pos, (scenario_start, scenario_name) in enumerate(
                scenario_starts
            ):
                scenario_end = (
                    scenario_starts[scenario_pos + 1][0]
                    if scenario_pos + 1 < len(scenario_starts)
                    else len(body_lines)
                )
                kind_match = SCENARIO_KIND_RE.match(scenario_name)
                kind = kind_match.group(1).lower() if kind_match else ''
                scenarios.append(
                    Scenario(
                        scenario_name,
                        kind,
                        '\n'.join(
                            body_lines[scenario_start + 1 : scenario_end]
                        ),
                        start + scenario_start + 2,
                    )
                )
            result.append(
                Requirement(
                    name,
                    '\n'.join(body_lines),
                    start + 1,
                    tuple(scenarios),
                    frozenset(
                        match.group(1).lower()
                        for line in body_lines
                        if (match := SCENARIO_NA_RE.match(line))
                    ),
                    relative,
                )
            )
    return result


def cited_paths(body: str) -> list[str]:
    return list(dict.fromkeys(PATH_RE.findall(body)))


def validation_command(docs: ChangeDocs) -> str:
    return handoff_config.VALIDATION_COMMAND.replace('<change>', docs.name)


def finding(
    docs: ChangeDocs,
    location: str,
    code: str,
    message: str,
    level: str = handoff_config.ERROR,
) -> Finding:
    return Finding(level, docs.name, location, code, message)


def decision_blocks(text: str) -> list[tuple[str, str, int]]:
    lines = text.splitlines()
    starts = [
        (i, m.group(1))
        for i, line in enumerate(lines)
        if (m := DECISION_RE.match(line))
    ]
    return [
        (
            name,
            '\n'.join(
                lines[
                    start + 1 : starts[pos + 1][0]
                    if pos + 1 < len(starts)
                    else len(lines)
                ]
            ),
            start + 1,
        )
        for pos, (start, name) in enumerate(starts)
    ]


def deduplicate(findings: list[Finding]) -> list[Finding]:
    """Drop only byte-identical repeats.

    The message carries the identity of the offending requirement, scenario
    or task, so it belongs in the key. Leaving it out collapses distinct
    defects that merely share a file and a code, and understates the debt.
    """
    unique: dict[tuple[str, str, str, str], Finding] = {}
    for finding in findings:
        unique.setdefault(
            (finding.level, finding.location, finding.code, finding.message),
            finding,
        )
    return list(unique.values())
