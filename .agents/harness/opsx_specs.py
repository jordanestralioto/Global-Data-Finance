"""Format check of the main specs behind ``opsx validate --specs``.

Every ``### Requirement:`` needs at least one ``#### Scenario:`` and every
scenario its own WHEN and THEN; in strict mode the requirement text must
also be normative. A scenario written with three hashes is reported as a
heading-level error instead of being silently attached to the requirement.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from harness.handoff_documents import REQUIREMENT_RE, SCENARIO_RE

WHEN_RE = re.compile(r'\bWHEN\b')
THEN_RE = re.compile(r'\bTHEN\b')
NORMATIVE_RE = re.compile(r'\b(SHALL|MUST)\b')
MISPLACED_SCENARIO_RE = re.compile(r'^###\s+Scenario:', re.I)


@dataclass
class SpecRequirement:
    """Um `### Requirement:` com seu texto e seus cenarios."""

    name: str
    preamble: list[str] = field(default_factory=list)
    scenarios: list[tuple[str, list[str]]] = field(default_factory=list)


def _finding(
    spec_id: str, requirement: str, code: str, message: str
) -> dict[str, str]:
    return {
        'spec': spec_id,
        'requirement': requirement,
        'code': code,
        'message': message,
    }


def parse_spec_blocks(lines: list[str]) -> list[SpecRequirement]:
    """Divide a spec em requisitos, cada um com preambulo e cenarios."""
    blocks: list[SpecRequirement] = []
    for line in lines:
        if match := REQUIREMENT_RE.match(line):
            blocks.append(SpecRequirement(name=match.group(1)))
        elif not blocks:
            continue
        elif match := SCENARIO_RE.match(line):
            blocks[-1].scenarios.append((match.group(1), []))
        elif blocks[-1].scenarios:
            blocks[-1].scenarios[-1][1].append(line)
        else:
            blocks[-1].preamble.append(line)
    return blocks


def _requirement_errors(
    spec_id: str, block: SpecRequirement, strict: bool
) -> list[dict[str, str]]:
    errors: list[dict[str, str]] = []
    if not block.scenarios:
        errors.append(
            _finding(
                spec_id,
                block.name,
                'requirement-without-scenario',
                'requisito sem nenhum `#### Scenario:`',
            )
        )
    preamble = '\n'.join(block.preamble)
    if strict and not NORMATIVE_RE.search(preamble):
        errors.append(
            _finding(
                spec_id,
                block.name,
                'requirement-not-normative',
                'requisito sem SHALL ou MUST no texto',
            )
        )
    for name, body in block.scenarios:
        text = '\n'.join(body)
        missing = [
            token
            for token, pattern in (('WHEN', WHEN_RE), ('THEN', THEN_RE))
            if not pattern.search(text)
        ]
        if missing:
            errors.append(
                _finding(
                    spec_id,
                    block.name,
                    'scenario-incomplete',
                    f'cenario {name!r} sem {" e ".join(missing)}',
                )
            )
    return errors


def validate_spec(
    path: Path, repo_root: Path, strict: bool
) -> list[dict[str, str]]:
    lines = path.read_text(encoding='utf-8').splitlines()
    spec_id = str(path.relative_to(repo_root))
    errors = [
        _finding(
            spec_id,
            '',
            'scenario-heading-level',
            'cenario com 3 hashtags; use exatamente 4',
        )
        for line in lines
        if MISPLACED_SCENARIO_RE.match(line)
    ]
    blocks = parse_spec_blocks(lines)
    if not blocks:
        errors.append(
            _finding(
                spec_id,
                '',
                'spec-without-requirement',
                'spec sem nenhum `### Requirement:`',
            )
        )
    for block in blocks:
        errors.extend(_requirement_errors(spec_id, block, strict))
    return errors


def validate_specs(
    specs_root: Path, repo_root: Path, strict: bool
) -> tuple[int, list[dict[str, str]]]:
    """Return how many main specs were checked and every format error."""
    paths = sorted(specs_root.glob('*/spec.md'))
    errors: list[dict[str, str]] = []
    for path in paths:
        errors.extend(validate_spec(path, repo_root, strict))
    return len(paths), errors
