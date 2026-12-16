"""Line policies applied by the diff-sanity gate."""

from __future__ import annotations

import pytest

from scripts.check_diff_sanity import scan_diff
from scripts.diff_sanity_policy import (
    check_bypass_violations,
    check_noqa_violations,
)

OUTER_ATTRIBUTE = '#' + '[' + 'allow(dead_code)]'
INNER_ATTRIBUTE = '#!' + '[' + 'expect(unused_imports)]'
RUFF_FILE_NOQA = '# ' + 'ruff: ' + 'noqa'
FLAKE8_FILE_NOQA = '# ' + 'flake8: ' + 'noqa'
PYRIGHT_IGNORE = '# ' + 'pyright: ' + 'ignore'
PYLINT_DISABLE = '# ' + 'pylint: ' + 'disable=invalid-name'
MYPY_IGNORE = '# ' + 'mypy: ' + 'ignore-errors'
BIOME_IGNORE = '// ' + 'biome-' + 'ignore lint/suspicious/noExplicitAny'
NOLINT_DIRECTIVE = '//' + 'nolint:errcheck'
SNAPSHOT_RULE_LINE = '\t' + 'debug' + 'ger (T100),'
SNAPSHOT_NOQA_LINE = '# ' + 'noqa'

pytestmark = pytest.mark.unit


@pytest.mark.parametrize('line', [OUTER_ATTRIBUTE, INNER_ATTRIBUTE])
def test_rust_lint_suppression_attributes_are_rejected(line: str) -> None:
    """Outer and inner Rust lint attributes are executable suppressions."""
    errors = check_bypass_violations(line, 'src/lib.rs', 7)

    assert len(errors) == 1
    assert 'Rust lint suppression' in errors[0]


@pytest.mark.parametrize('line', [RUFF_FILE_NOQA, FLAKE8_FILE_NOQA])
def test_file_level_noqa_exemptions_are_rejected(line: str) -> None:
    """File-level Ruff and flake8 exemptions are executable suppressions."""
    errors = check_noqa_violations(line, 'src/module.py', 1)

    assert len(errors) == 1
    assert '[BYPASS]' in errors[0]


@pytest.mark.parametrize(
    ('line', 'path'),
    [
        (PYRIGHT_IGNORE, 'src/module.py'),
        (PYLINT_DISABLE, 'src/module.py'),
        (MYPY_IGNORE, 'src/module.py'),
        (BIOME_IGNORE, 'src/app.ts'),
        (NOLINT_DIRECTIVE, 'src/main.go'),
    ],
)
def test_checker_specific_suppression_comments_are_rejected(
    line: str, path: str
) -> None:
    """Checker-specific inline and file suppressions are blocked."""
    errors = check_bypass_violations(line, path, 3)

    assert len(errors) == 1
    assert '[BYPASS]' in errors[0]


@pytest.mark.parametrize(
    'line',
    [
        'value = compute()  # allow (legacy input)',
        'page = fetch()  # expect(3) results per page',
    ],
)
def test_comments_mentioning_allow_or_expect_are_accepted(line: str) -> None:
    """Prose in a Python comment is not a Rust attribute."""
    assert check_bypass_violations(line, 'src/module.py', 7) == []


def test_lint_policy_snapshot_rule_names_are_not_debug_statements() -> None:
    """A generated policy snapshot lists rule names, not executable code."""
    diff = (
        '+++ b/.lint-policy.snapshot\n'
        '@@ -0,0 +1,2 @@\n'
        f'+{SNAPSHOT_RULE_LINE}\n'
        f'+{SNAPSHOT_NOQA_LINE}\n'
    )

    errors = scan_diff(diff)

    assert len(errors) == 1
    assert '.lint-policy.snapshot:2: [BYPASS]' in errors[0]
