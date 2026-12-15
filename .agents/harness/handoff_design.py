"""Design checks: decisions, rejected alternatives and the glossary.

Every ``### Dn:`` decision must cite a concrete repository path and name the
alternative it rejected; ``## Open Questions`` may not keep an unanswered
question; and every acronym used in the change prose must be defined in
``## Glossary`` unless it is common vocabulary.
"""

from __future__ import annotations

import re

from harness import handoff_config
from harness.handoff_documents import (
    ChangeDocs,
    Finding,
    cited_paths,
    decision_blocks,
    finding,
    section_body,
    strip_fences,
)

INLINE_CODE_RE = re.compile(r'`[^`]*`')
ACRONYM_RE = re.compile(r'\b[A-Z][A-Z0-9]{1,}(?:_[A-Z0-9]+)*\b')
BASE_ACRONYM_STOPLIST = frozenset(
    {
        'ADR',
        'API',
        'AS',
        'BUT',
        'CI',
        'CLI',
        'CPU',
        'CSV',
        'DRY',
        'E2E',
        'ELSE',
        'GIVEN',
        'HTML',
        'HTTP',
        'HTTPS',
        'ID',
        'IF',
        'IO',
        'JSON',
        'MAY',
        'MB',
        'MUST',
        'N/A',
        'NO',
        'NOT',
        'OK',
        'OPSX',
        'OR',
        'QA',
        'RAM',
        'README',
        'REST',
        'SDK',
        'SHALL',
        'SHOULD',
        'SQL',
        'TDD',
        'THEN',
        'UI',
        'URI',
        'URL',
        'UTC',
        'UUID',
        'UX',
        'WHEN',
        'XML',
        'YAML',
    }
)
ACRONYM_STOPLIST = BASE_ACRONYM_STOPLIST | frozenset(
    handoff_config.config_list('glossaryStoplist')
)
GLOSSARY_HEADING_RE = re.compile(r'^##\s+Glossary\s*$', re.I)
OPEN_QUESTIONS_RE = re.compile(r'^##\s+Open Questions\s*$', re.I)
DECISIONS_RE = re.compile(r'^##\s+Decisions\s*$', re.I)
REJECTED_RE = re.compile(
    r'\b(?:rejected|alternative|instead of|considered)\b', re.I
)


def check_design(docs: ChangeDocs) -> list[Finding]:
    if not docs.design.strip():
        return [
            finding(
                docs,
                'design.md',
                'artifact-missing',
                'design.md is missing or empty.',
            )
        ]
    findings: list[Finding] = []
    glossary = section_body(docs.design, GLOSSARY_HEADING_RE)
    if glossary is None or not glossary.strip():
        findings.append(
            finding(
                docs,
                'design.md',
                'glossary-missing',
                'A non-empty "## Glossary" section is required.',
            )
        )
    decisions = decision_blocks(section_body(docs.design, DECISIONS_RE) or '')
    if not decisions:
        findings.append(
            finding(
                docs,
                'design.md',
                'decisions-missing',
                'Each design decision must have a "### Dn:" heading.',
            )
        )
    for name, body, line in decisions:
        if not REJECTED_RE.search(body):
            findings.append(
                finding(
                    docs,
                    f'design.md:{line}',
                    'alternatives-missing',
                    f'Decision {name!r} has no rejected alternative.',
                )
            )
        if not cited_paths(body):
            findings.append(
                finding(
                    docs,
                    f'design.md:{line}',
                    'decision-no-path',
                    f'Decision {name!r} has no concrete repository path.',
                )
            )
    questions = section_body(docs.design, OPEN_QUESTIONS_RE)
    if questions:
        findings.extend(
            finding(
                docs,
                'design.md',
                'open-question',
                f'Unanswered question: {line.strip()!r}.',
            )
            for line in strip_fences(questions).splitlines()
            if line.strip().endswith('?')
        )
    return findings


def check_glossary_coverage(docs: ChangeDocs) -> list[Finding]:
    glossary = section_body(docs.design, GLOSSARY_HEADING_RE)
    if glossary is None:
        return []
    prose = '\n'.join((docs.proposal, docs.design, docs.tasks))
    prose = INLINE_CODE_RE.sub(' ', strip_fences(prose))
    prose = '\n'.join(
        line for line in prose.splitlines() if not line.startswith('#')
    )
    used = set(ACRONYM_RE.findall(prose))
    defined = set(ACRONYM_RE.findall(glossary))
    missing = sorted(used - defined - ACRONYM_STOPLIST)
    return (
        []
        if not missing
        else [
            finding(
                docs,
                'design.md',
                'glossary-incomplete',
                'Acronyms absent from Glossary: ' + ', '.join(missing),
            )
        ]
    )
