"""Repository context and ``openspec/handoff.json`` of the readiness gate.

The gate operates on the repository that contains the working directory.
Repository-specific values live in ``openspec/handoff.json``; this module
loads them once and reports every invalid value, so the gate never turns an
invalid configuration into an empty successful run. The other gate modules
read these values through this module at call time.
"""

from __future__ import annotations

import json

from harness.paths import repo_root

REPO_ROOT = repo_root()
CHANGES_ROOT = REPO_ROOT / 'openspec' / 'changes'
CONFIG_PATH = REPO_ROOT / 'openspec' / 'handoff.json'
SUPPORTED_SCHEMA = 'spec-driven'
ERROR = 'error'

DEFAULT_TEST_ROOTS = ('tests/', 'test/', 'spec/', '__tests__/')
DEFAULT_SOURCE_ROOTS = (
    'src',
    'lib',
    'app',
    'pkg',
    'internal',
    'tests',
    'test',
    'docs',
    'scripts',
    'dashboard',
    'openspec',
    '.agents',
    '.github',
)


def load_config() -> tuple[dict[str, object], str | None]:
    if not CONFIG_PATH.is_file():
        return {}, None
    try:
        value = json.loads(CONFIG_PATH.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError) as exc:
        return {}, f'{CONFIG_PATH.relative_to(REPO_ROOT)}: {exc}'
    if not isinstance(value, dict):
        return {}, 'openspec/handoff.json must contain a JSON object'
    return value, None


CONFIG, CONFIG_ERROR = load_config()


def config_list(key: str) -> tuple[str, ...]:
    value = CONFIG.get(key)
    if not isinstance(value, list) or not all(
        isinstance(item, str) and item for item in value
    ):
        return ()
    return tuple(value)


TEST_ROOTS = config_list('testRoots') or DEFAULT_TEST_ROOTS
SOURCE_ROOTS = config_list('sourceRoots') or DEFAULT_SOURCE_ROOTS
VALIDATION_COMMAND = str(CONFIG.get('validationCommand') or '')
EVIDENCE_PATH = str(CONFIG.get('evidencePath') or 'evidence/gate-report.json')
EVIDENCE_VERIFIER = str(
    CONFIG.get('evidenceVerifier') or '.agents/scripts/harness_verify.py'
)
SEMANTIC_EVIDENCE_PATH = 'evidence/verification-report.json'


def config_errors() -> list[str]:
    """Every defect of ``openspec/handoff.json``, in reporting order."""
    errors: list[str] = []
    if CONFIG_ERROR:
        errors.append(CONFIG_ERROR)
    errors.extend(
        f'{key} must be a non-empty list of non-empty strings.'
        for key in ('testRoots', 'sourceRoots', 'glossaryStoplist')
        if key in CONFIG and not config_list(key)
    )
    for key in ('validationCommand', 'evidencePath', 'evidenceVerifier'):
        value = CONFIG.get(key)
        if not isinstance(value, str) or not value.strip():
            errors.append(f'{key} must be a non-empty string.')
    if isinstance(CONFIG.get('validationCommand'), str) and (
        '<change>' not in VALIDATION_COMMAND
        or '--evidence-path' not in VALIDATION_COMMAND
    ):
        errors.append(
            'validationCommand must produce per-change evidence and '
            'contain both --evidence-path and <change>.'
        )
    if isinstance(CONFIG.get('evidencePath'), str) and EVIDENCE_PATH != (
        'evidence/gate-report.json'
    ):
        errors.append('evidencePath must be evidence/gate-report.json.')
    exemptions = CONFIG.get('legacyExemptions', {})
    if not isinstance(exemptions, dict):
        errors.append('legacyExemptions must be an object.')
    elif any(
        not isinstance(value, dict)
        or not isinstance(value.get('reason'), str)
        or not value.get('reason', '').strip()
        or not isinstance(value.get('removeWhen'), str)
        or not value.get('removeWhen', '').strip()
        for value in exemptions.values()
    ):
        errors.append(
            'Every legacy exemption requires string reason and removeWhen.'
        )
    return errors
