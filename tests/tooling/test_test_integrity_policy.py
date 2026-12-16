"""Regression tests for hash-bound test-integrity authorizations."""

import json
from pathlib import Path

import pytest

from scripts.patch_hashes import file_patch_hashes
from tests.tooling.test_local_quality_gates import (
    TEST_INTEGRITY,
    initialize_git_repository,
    run_gate,
    run_git,
    stage_assertion_reduction_policy,
    staged_test_patch_hash,
)

pytestmark = pytest.mark.unit


def test_test_integrity_accepts_one_exact_hash_bound_reduction(
    tmp_path: Path,
) -> None:
    """A structured authorization must match the complete staged patch."""
    initialize_git_repository(tmp_path)
    test_file = tmp_path / 'tests' / 'test_guarded.py'
    test_file.parent.mkdir()
    test_file.write_text(
        'def test_guarded() -> None:\n    assert 1 == 1\n    assert 2 == 2\n',
        encoding='utf-8',
    )
    run_git(tmp_path, 'add', '--', 'tests/test_guarded.py')
    run_git(tmp_path, 'commit', '--quiet', '-m', 'baseline')

    test_file.write_text(
        'def test_guarded() -> None:\n    assert 1 == 1\n',
        encoding='utf-8',
    )
    run_git(tmp_path, 'add', '--', 'tests/test_guarded.py')
    digest = staged_test_patch_hash(tmp_path)
    stage_assertion_reduction_policy(
        tmp_path,
        entries=[
            {
                'path': 'tests/test_guarded.py',
                'diff_sha256': digest,
                'replacement_test_ids': [
                    'tests/test_guarded.py::test_guarded'
                ],
                'reason': 'The assertion is covered by the replacement test.',
            }
        ],
    )

    result = run_gate(TEST_INTEGRITY, tmp_path)

    assert result.returncode == 0, result.stderr


def test_test_integrity_rejects_an_authorization_for_an_altered_patch(
    tmp_path: Path,
) -> None:
    """Changing a reduction after approval invalidates its recorded hash."""
    initialize_git_repository(tmp_path)
    test_file = tmp_path / 'tests' / 'test_guarded.py'
    test_file.parent.mkdir()
    test_file.write_text(
        'def test_guarded() -> None:\n    assert 1 == 1\n    assert 2 == 2\n',
        encoding='utf-8',
    )
    run_git(tmp_path, 'add', '--', 'tests/test_guarded.py')
    run_git(tmp_path, 'commit', '--quiet', '-m', 'baseline')

    test_file.write_text(
        'def test_guarded() -> None:\n    assert 1 == 1\n',
        encoding='utf-8',
    )
    run_git(tmp_path, 'add', '--', 'tests/test_guarded.py')
    digest = staged_test_patch_hash(tmp_path)
    stage_assertion_reduction_policy(
        tmp_path,
        entries=[
            {
                'path': 'tests/test_guarded.py',
                'diff_sha256': digest,
                'replacement_test_ids': [
                    'tests/test_guarded.py::test_guarded'
                ],
                'reason': 'The assertion is covered by the replacement test.',
            }
        ],
    )

    test_file.write_text(
        'def test_guarded() -> None:\n    assert 1 == 2\n',
        encoding='utf-8',
    )
    run_git(tmp_path, 'add', '--', 'tests/test_guarded.py')

    result = run_gate(TEST_INTEGRITY, tmp_path)

    assert result.returncode == 1
    assert 'diff_sha256' in result.stderr


def test_test_integrity_rejects_an_inline_reduction_approval(
    tmp_path: Path,
) -> None:
    """Inline comments cannot bypass a hash-bound authorization."""
    initialize_git_repository(tmp_path)
    test_file = tmp_path / 'tests' / 'test_guarded.py'
    test_file.parent.mkdir()
    test_file.write_text(
        'def test_guarded() -> None:\n    assert 1 == 1\n    assert 2 == 2\n',
        encoding='utf-8',
    )
    run_git(tmp_path, 'add', '--', 'tests/test_guarded.py')
    run_git(tmp_path, 'commit', '--quiet', '-m', 'baseline')

    test_file.write_text(
        'def test_guarded() -> None:\n'
        '    assert 1 == 1\n'
        '    # allow-assertion-reduction: misleading approval\n',
        encoding='utf-8',
    )
    run_git(tmp_path, 'add', '--', 'tests/test_guarded.py')

    result = run_gate(TEST_INTEGRITY, tmp_path)

    assert result.returncode == 1
    assert '[TEST_INTEGRITY]' in result.stderr


def test_test_integrity_rejects_a_nonexistent_replacement_selector(
    tmp_path: Path,
) -> None:
    """A hash match is insufficient when the replacement test is fictional."""
    initialize_git_repository(tmp_path)
    test_file = tmp_path / 'tests' / 'test_guarded.py'
    test_file.parent.mkdir()
    test_file.write_text(
        'def test_guarded() -> None:\n    assert 1 == 1\n    assert 2 == 2\n',
        encoding='utf-8',
    )
    run_git(tmp_path, 'add', '--', 'tests/test_guarded.py')
    run_git(tmp_path, 'commit', '--quiet', '-m', 'baseline')

    test_file.write_text(
        'def test_guarded() -> None:\n    assert 1 == 1\n',
        encoding='utf-8',
    )
    run_git(tmp_path, 'add', '--', 'tests/test_guarded.py')
    digest = staged_test_patch_hash(tmp_path)
    stage_assertion_reduction_policy(
        tmp_path,
        entries=[
            {
                'path': 'tests/test_guarded.py',
                'diff_sha256': digest,
                'replacement_test_ids': [
                    'tests/test_guarded.py::test_missing'
                ],
                'reason': 'The replacement test is intentionally invalid.',
            }
        ],
    )

    result = run_gate(TEST_INTEGRITY, tmp_path)

    assert result.returncode == 1
    assert 'incomplete' in result.stderr


def test_test_integrity_rejects_legacy_reduction_alias(
    tmp_path: Path,
) -> None:
    """Legacy path-to-reason aliases cannot authorize assertion loss."""
    initialize_git_repository(tmp_path)
    test_file = tmp_path / 'tests' / 'test_guarded.py'
    test_file.parent.mkdir()
    test_file.write_text(
        'def test_guarded() -> None:\n    assert 1 == 1\n    assert 2 == 2\n',
        encoding='utf-8',
    )
    run_git(tmp_path, 'add', '--', 'tests/test_guarded.py')
    run_git(tmp_path, 'commit', '--quiet', '-m', 'baseline')
    test_file.write_text(
        'def test_guarded() -> None:\n    assert 1 == 1\n',
        encoding='utf-8',
    )
    run_git(tmp_path, 'add', '--', 'tests/test_guarded.py')
    stage_assertion_reduction_policy(
        tmp_path,
        entries=[],
        alias={'tests/test_guarded.py': 'legacy reason'},
    )

    result = run_gate(TEST_INTEGRITY, tmp_path)

    assert result.returncode == 1
    assert 'allowed_reductions is not' in result.stderr


def test_test_integrity_rejects_incomplete_reduction_authorization(
    tmp_path: Path,
) -> None:
    """Hash, reason, and replacement test IDs are all required fields."""
    initialize_git_repository(tmp_path)
    test_file = tmp_path / 'tests' / 'test_guarded.py'
    test_file.parent.mkdir()
    test_file.write_text(
        'def test_guarded() -> None:\n    assert 1 == 1\n    assert 2 == 2\n',
        encoding='utf-8',
    )
    run_git(tmp_path, 'add', '--', 'tests/test_guarded.py')
    run_git(tmp_path, 'commit', '--quiet', '-m', 'baseline')
    test_file.write_text(
        'def test_guarded() -> None:\n    assert 1 == 1\n',
        encoding='utf-8',
    )
    run_git(tmp_path, 'add', '--', 'tests/test_guarded.py')
    stage_assertion_reduction_policy(
        tmp_path,
        entries=[
            {
                'path': 'tests/test_guarded.py',
                'diff_sha256': '0' * 64,
                'reason': 'Missing replacement test identity.',
            }
        ],
    )

    result = run_gate(TEST_INTEGRITY, tmp_path)

    assert result.returncode == 1
    assert 'incomplete' in result.stderr


def test_test_integrity_rejects_duplicate_and_stale_reduction_entries(
    tmp_path: Path,
) -> None:
    """Each authorization is one-use: duplicate and unrelated entries fail."""
    initialize_git_repository(tmp_path)
    test_file = tmp_path / 'tests' / 'test_guarded.py'
    test_file.parent.mkdir()
    test_file.write_text(
        'def test_guarded() -> None:\n    assert 1 == 1\n    assert 2 == 2\n',
        encoding='utf-8',
    )
    run_git(tmp_path, 'add', '--', 'tests/test_guarded.py')
    run_git(tmp_path, 'commit', '--quiet', '-m', 'baseline')
    test_file.write_text(
        'def test_guarded() -> None:\n    assert 1 == 1\n',
        encoding='utf-8',
    )
    run_git(tmp_path, 'add', '--', 'tests/test_guarded.py')
    digest = staged_test_patch_hash(tmp_path)
    entry = {
        'path': 'tests/test_guarded.py',
        'diff_sha256': digest,
        'replacement_test_ids': ['tests/test_guarded.py::test_guarded'],
        'reason': 'The assertion is covered by the replacement test.',
    }
    stale_entry = {
        'path': 'tests/test_other.py',
        'diff_sha256': '0' * 64,
        'replacement_test_ids': ['tests/test_guarded.py::test_guarded'],
        'reason': 'This entry is not for the current patch.',
    }
    stage_assertion_reduction_policy(
        tmp_path, entries=[entry, entry, stale_entry]
    )

    result = run_gate(TEST_INTEGRITY, tmp_path)

    assert result.returncode == 1
    assert 'duplicate reduction authorization' in result.stderr
    assert 'stale assertion reduction' in result.stderr


def _guarded_module(*values: int) -> str:
    """Return a test module that asserts each value equals itself."""
    body = ''.join(f'    assert {value} == {value}\n' for value in values)
    return f'def test_guarded() -> None:\n{body}'


def _stage_guarded(repo: Path, *values: int) -> None:
    """Rewrite and stage the guarded test module."""
    (repo / 'tests' / 'test_guarded.py').write_text(
        _guarded_module(*values), encoding='utf-8'
    )
    run_git(repo, 'add', '--', 'tests/test_guarded.py')


def _authorize_guarded_reduction(repo: Path, digest: str) -> None:
    """Stage one reduction entry for the guarded test module."""
    stage_assertion_reduction_policy(
        repo,
        entries=[
            {
                'path': 'tests/test_guarded.py',
                'diff_sha256': digest,
                'replacement_test_ids': [
                    'tests/test_guarded.py::test_guarded'
                ],
                'reason': 'The remaining assertion covers the behavior.',
            }
        ],
    )


def _tag_guarded_baseline(repo: Path, *values: int) -> None:
    """Commit the guarded module and tag it as the release base."""
    initialize_git_repository(repo)
    (repo / 'tests').mkdir()
    _stage_guarded(repo, *values)
    run_git(repo, 'commit', '--quiet', '-m', 'baseline')
    run_git(repo, 'tag', 'v0.0.1')


def _commit_patch_hash(repo: Path) -> str:
    """Hash the staged commit patch alone, ignoring the base-tag binding."""
    diff = run_git(
        repo, 'diff', '--no-color', '-U1', '--no-renames', '--cached'
    )
    return file_patch_hashes(diff.stdout)['tests/test_guarded.py']


def test_reduction_since_the_base_tag_binds_to_the_cumulative_patch(
    tmp_path: Path,
) -> None:
    """One entry passes the commit hook and the ranged CI check alike."""
    _tag_guarded_baseline(tmp_path, 1, 2, 3)
    _stage_guarded(tmp_path, 1, 2)
    _authorize_guarded_reduction(tmp_path, staged_test_patch_hash(tmp_path))
    run_git(tmp_path, 'commit', '--quiet', '-m', 'first reduction')
    _stage_guarded(tmp_path, 1)
    _authorize_guarded_reduction(tmp_path, staged_test_patch_hash(tmp_path))

    staged = run_gate(TEST_INTEGRITY, tmp_path)
    run_git(tmp_path, 'commit', '--quiet', '-m', 'second reduction')
    ranged = run_gate(TEST_INTEGRITY, tmp_path, '--range', 'v0.0.1...HEAD')

    assert staged.returncode == 0, staged.stderr
    assert ranged.returncode == 0, ranged.stderr


def test_commit_patch_hash_cannot_authorize_a_cumulative_reduction(
    tmp_path: Path,
) -> None:
    """The commit hook rejects the hash that the ranged CI check rejects."""
    _tag_guarded_baseline(tmp_path, 1, 2, 3)
    _stage_guarded(tmp_path, 1, 2)
    _authorize_guarded_reduction(tmp_path, staged_test_patch_hash(tmp_path))
    run_git(tmp_path, 'commit', '--quiet', '-m', 'first reduction')
    _stage_guarded(tmp_path, 1)
    _authorize_guarded_reduction(tmp_path, _commit_patch_hash(tmp_path))

    result = run_gate(TEST_INTEGRITY, tmp_path)

    assert result.returncode == 1
    assert 'does not match the inspected patch' in result.stderr


def test_reduction_absent_from_the_base_diff_binds_to_the_commit_patch(
    tmp_path: Path,
) -> None:
    """Without a cumulative reduction the entry stays bound to the commit."""
    _tag_guarded_baseline(tmp_path, 1)
    _stage_guarded(tmp_path, 1, 2, 3)
    run_git(tmp_path, 'commit', '--quiet', '-m', 'strengthen')
    _stage_guarded(tmp_path, 1, 2)
    digest = staged_test_patch_hash(tmp_path)
    _authorize_guarded_reduction(tmp_path, digest)

    result = run_gate(TEST_INTEGRITY, tmp_path)

    assert digest == _commit_patch_hash(tmp_path)
    assert result.returncode == 0, result.stderr


def _stage_deletion_policy(repo: Path, path: str) -> None:
    """Stage a policy that authorizes deleting one test module."""
    policy = {
        'allowed_deletions': {path: 'Renamed without changing its tests.'},
        'allowed_assertion_reductions': [],
    }
    (repo / '.test-integrity-policy.json').write_text(
        json.dumps(policy), encoding='utf-8'
    )
    run_git(repo, 'add', '--', '.test-integrity-policy.json')


def test_deletion_paired_as_a_rename_since_the_base_tag_is_not_stale(
    tmp_path: Path,
) -> None:
    """The commit hook and the ranged CI check agree on a renamed module."""
    _tag_guarded_baseline(tmp_path, 1, 2, 3)
    run_git(tmp_path, 'mv', 'tests/test_guarded.py', 'tests/test_renamed.py')
    _stage_deletion_policy(tmp_path, 'tests/test_guarded.py')
    run_git(tmp_path, 'commit', '--quiet', '-m', 'rename the module')
    (tmp_path / 'README.md').write_text('Unrelated.\n', encoding='utf-8')
    run_git(tmp_path, 'add', '--', 'README.md')

    staged = run_gate(TEST_INTEGRITY, tmp_path)
    ranged = run_gate(TEST_INTEGRITY, tmp_path, '--range', 'v0.0.1...HEAD')

    assert staged.returncode == 0, staged.stderr
    assert ranged.returncode == 0, ranged.stderr
