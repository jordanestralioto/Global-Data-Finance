"""Mechanical evidence: gate reports, behavioral transcripts and spec sync.

A completed change must carry current, green structured gate evidence
checked by the configured verifier; it may declare an operator-attested
behavioral transcript with its own validator; and its delta specs must be
exactly synchronized with the main specs.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys

from harness import handoff_config
from harness.handoff_documents import ChangeDocs, Finding, finding, read_text
from harness.sync_specs import sync_change


def check_evidence(docs: ChangeDocs) -> list[Finding]:
    evidence = docs.root / handoff_config.EVIDENCE_PATH
    if not evidence.is_file():
        return [
            finding(
                docs,
                handoff_config.EVIDENCE_PATH,
                'evidence-missing',
                'Versioned structured gate evidence is missing.',
            )
        ]
    verifier = handoff_config.REPO_ROOT / handoff_config.EVIDENCE_VERIFIER
    if not verifier.is_file():
        return [
            finding(
                docs,
                handoff_config.EVIDENCE_VERIFIER,
                'evidence-verifier-missing',
                'Configured evidence verifier does not exist.',
            )
        ]
    venv_py = handoff_config.REPO_ROOT / '.venv/bin/python'
    py = str(venv_py) if venv_py.is_file() else sys.executable
    result = subprocess.run(
        [py, str(verifier), '--verify-evidence', str(evidence)],
        cwd=handoff_config.REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode == 0:
        return []
    detail = (result.stderr or result.stdout).strip().splitlines()
    summary = detail[-1] if detail else f'exit {result.returncode}'
    return [
        finding(
            docs,
            handoff_config.EVIDENCE_PATH,
            'evidence-invalid',
            f'Structured evidence is not current and green: {summary}',
        )
    ]


def _manifest_nested_values(
    docs: ChangeDocs, section_name: str
) -> dict[str, str]:
    """Read scalar values from one two-level manifest section."""
    values: dict[str, str] = {}
    in_section = False
    for raw_line in read_text(docs.root / '.openspec.yaml').splitlines():
        indent = len(raw_line) - len(raw_line.lstrip())
        stripped = raw_line.strip()
        if indent == 0:
            in_section = stripped == f'{section_name}:'
            continue
        if in_section and indent == 2:
            key, separator, value = stripped.partition(':')
            if separator and value.strip():
                values[key] = value.strip().strip('"\'')
    return values


def check_supervised_behavioral_evidence(docs: ChangeDocs) -> list[Finding]:
    """Validate a manifest-declared operator-attested behavioral transcript."""
    values = _manifest_nested_values(docs, 'behavioral_evidence')
    raw_path = values.get('path')
    raw_validator = values.get('validator')
    if raw_path is None and raw_validator is None:
        return []
    if not raw_path or not raw_validator:
        return [
            finding(
                docs,
                '.openspec.yaml',
                'supervised-transcript-config',
                'behavioral_evidence requires path and validator.',
            )
        ]
    evidence_path = (docs.root / raw_path).resolve()
    validator_path = (handoff_config.REPO_ROOT / raw_validator).resolve()
    try:
        evidence_path.relative_to(docs.root.resolve())
        validator_path.relative_to(handoff_config.REPO_ROOT.resolve())
    except ValueError:
        return [
            finding(
                docs,
                '.openspec.yaml',
                'supervised-transcript-config',
                'behavioral_evidence paths must remain inside the repository.',
            )
        ]
    if not evidence_path.is_file() or not validator_path.is_file():
        return [
            finding(
                docs,
                raw_path,
                'supervised-transcript-missing',
                'Declared behavioral evidence or validator is missing.',
            )
        ]
    spec = importlib.util.spec_from_file_location(
        f'supervised_transcript_validator_{id(docs)}', validator_path
    )
    if spec is None or spec.loader is None:
        return [
            finding(
                docs,
                raw_validator,
                'supervised-transcript-validator',
                'Unable to load the declared behavioral evidence validator.',
            )
        ]
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
        errors = module.validate_transcript_file(
            evidence_path, handoff_config.REPO_ROOT
        )
    except (
        AttributeError,
        ImportError,
        OSError,
        RuntimeError,
        SyntaxError,
    ) as exc:
        return [
            finding(
                docs,
                raw_validator,
                'supervised-transcript-validator',
                f'Behavioral evidence validator failed: {exc}.',
            )
        ]
    return [
        finding(
            docs,
            raw_path,
            'supervised-transcript-invalid',
            message,
        )
        for message in errors
    ]


def check_delta_sync_state(docs: ChangeDocs) -> list[Finding]:
    """Check the exact operation-aware result owned by ``sync_specs.py``."""
    try:
        docs.root.resolve().relative_to(handoff_config.CHANGES_ROOT.resolve())
    except ValueError:
        return []
    _, issues = sync_change(handoff_config.REPO_ROOT, docs.name, write=False)
    return [
        finding(
            docs,
            f'specs/{issue.capability}/spec.md',
            issue.code,
            issue.message,
        )
        for issue in issues
    ]
