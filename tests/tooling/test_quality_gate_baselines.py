"""Unit tests for complexipy, vulture, and bandit identity-baseline gates."""

from __future__ import annotations

import json
import subprocess
from collections import Counter
from pathlib import Path

import pytest

from scripts import (
    check_bandit,
    check_baseline_ratchet,
    check_complexipy,
    check_ruff_strict,
    check_vulture,
    gate_baseline,
    print_lint_policy,
)
from tests.support.git_repository import initialize_git_repository, run_git

pytestmark = pytest.mark.unit


def _completed(
    returncode: int,
    stdout: str = '',
    stderr: str = '',
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=['uv'],
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
    )


def test_enclosing_symbol_resolves_module_class_and_method(
    tmp_path: Path,
) -> None:
    module = tmp_path / 'sample.py'
    module.write_text(
        'TOP = 1\n'
        '\n'
        'class Box:\n'
        '    VALUE = 2\n'
        '\n'
        '    def compute(self) -> int:\n'
        '        return self.VALUE\n',
        encoding='utf-8',
    )
    cache: dict[Path, list[gate_baseline.ScopeSpan]] = {}

    assert gate_baseline.enclosing_symbol_for_line(module, 1, cache) == (
        '<module>'
    )
    assert gate_baseline.enclosing_symbol_for_line(module, 4, cache) == 'Box'
    assert gate_baseline.enclosing_symbol_for_line(module, 7, cache) == (
        'Box.compute'
    )


def test_complexipy_rejects_replacement_and_cap_growth(
    capsys: pytest.CaptureFixture[str],
) -> None:
    old_id = check_complexipy.ComplexityIdentity('src/a.py', 'old_fn')
    same_id = check_complexipy.ComplexityIdentity('src/b.py', 'kept_fn')
    new_id = check_complexipy.ComplexityIdentity('src/c.py', 'new_fn')

    baseline = {
        old_id: check_complexipy.ComplexityRecord(count=1, max_complexity=18),
        same_id: check_complexipy.ComplexityRecord(count=1, max_complexity=16),
    }
    current = {
        same_id: check_complexipy.ComplexityRecord(count=1, max_complexity=17),
        new_id: check_complexipy.ComplexityRecord(count=1, max_complexity=19),
    }

    rc = check_complexipy.report_comparison(
        current,
        baseline,
        max_complexity=15,
        native_exit_code=1,
    )

    err = capsys.readouterr().err
    assert rc == 1
    assert '+ NEW (1): src/c.py::new_fn (complexity=19 > 15)' in err
    assert '+ GREW: src/b.py::kept_fn (complexity=17 > baselined 16)' in err
    assert '- STALE (1): src/a.py::old_fn' in err


def test_complexipy_fails_closed_on_parse_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_run(
        command: list[str], **_kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        out_index = command.index('--output') + 1
        Path(command[out_index]).write_text('[]', encoding='utf-8')
        return _completed(
            1,
            stdout='error: Failed to process bad.py - check syntax\n',
        )

    monkeypatch.setattr(check_complexipy, 'run_process', fake_run)

    with pytest.raises(
        gate_baseline.GateBaselineError,
        match='complexipy failed to process input',
    ):
        check_complexipy.collect_findings(tmp_path, ('src',), 15)


@pytest.mark.parametrize('native_rc', [1, 2])
def test_vulture_maps_invalid_input_and_args_to_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    native_rc: int,
) -> None:
    monkeypatch.setattr(
        check_vulture,
        'run_process',
        lambda *_args, **_kwargs: _completed(
            native_rc, stderr='invalid syntax or args'
        ),
    )

    with pytest.raises(
        gate_baseline.GateBaselineError,
        match=f'native_exit_code={native_rc}',
    ):
        check_vulture.collect_findings(tmp_path, ('src',), 60)


def test_vulture_rejects_replacement_finding_with_same_total(
    capsys: pytest.CaptureFixture[str],
) -> None:
    old_id = check_vulture.VultureIdentity(
        'src/a.py', 'old_fn', "unused function 'old_fn'"
    )
    new_id = check_vulture.VultureIdentity(
        'src/b.py', 'new_fn', "unused function 'new_fn'"
    )

    rc = gate_baseline.report_counter_comparison(
        Counter({new_id: 1}),
        Counter({old_id: 1}),
        tag=check_vulture.TAG,
        title='unused-definition or unreachable-code policy violations',
        render=lambda item: item.render(),
        native_exit_code=3,
    )

    err = capsys.readouterr().err
    assert rc == 1
    assert 'native_exit_code=3' in err
    assert "+ NEW (1): src/b.py::new_fn: unused function 'new_fn'" in err
    assert "- STALE (1): src/a.py::old_fn: unused function 'old_fn'" in err


def test_vulture_parses_unused_and_unreachable_with_ast_scope(
    tmp_path: Path,
) -> None:
    sample = tmp_path / 'mod.py'
    sample.write_text(
        'def dead_fn() -> int:\n    return 1\n    x = 2\n',
        encoding='utf-8',
    )
    stdout = (
        f"{sample}:1: unused function 'dead_fn' (60% confidence)\n"
        f"{sample}:3: unreachable code after 'return' (100% confidence)\n"
    )

    counts = check_vulture.parse_vulture_output(stdout, tmp_path)

    assert counts == Counter(
        {
            check_vulture.VultureIdentity(
                'mod.py', 'dead_fn', "unused function 'dead_fn'"
            ): 1,
            check_vulture.VultureIdentity(
                'mod.py', 'dead_fn', "unreachable code after 'return'"
            ): 1,
        }
    )


def test_bandit_fails_closed_when_json_errors_present_even_on_exit_zero(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = json.dumps(
        {
            'errors': [
                {
                    'filename': 'src/bad.py',
                    'reason': 'syntax error while parsing AST from file',
                }
            ],
            'results': [],
        }
    )
    monkeypatch.setattr(
        check_bandit,
        'run_process',
        lambda *_args, **_kwargs: _completed(0, stdout=payload),
    )

    with pytest.raises(
        gate_baseline.GateBaselineError,
        match=r'bandit reported scan errors: src/bad\.py',
    ):
        check_bandit.collect_findings(tmp_path, ('src',))


def test_bandit_rejects_replacement_finding_with_same_total(
    capsys: pytest.CaptureFixture[str],
) -> None:
    old_id = check_bandit.BanditIdentity(
        'scripts/process_runner.py',
        'B603',
        'run_process',
        'subprocess call - check for execution of untrusted input.',
    )
    new_id = check_bandit.BanditIdentity(
        'src/app.py',
        'B602',
        'run_shell',
        'subprocess call with shell=True identified, security issue.',
    )

    rc = gate_baseline.report_counter_comparison(
        Counter({new_id: 1}),
        Counter({old_id: 1}),
        tag=check_bandit.TAG,
        title='Bandit SAST policy violations',
        render=lambda item: item.render(),
        native_exit_code=1,
    )

    err = capsys.readouterr().err
    assert rc == 1
    assert '+ NEW (1): src/app.py::run_shell [B602]' in err
    assert '- STALE (1): scripts/process_runner.py::run_process [B603]' in err


def test_complexipy_uses_temporary_cache_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured_commands: list[list[str]] = []

    def fake_run(
        command: list[str], **_kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        captured_commands.append(command)
        out_index = command.index('--output') + 1
        Path(command[out_index]).write_text('[]', encoding='utf-8')
        return _completed(0)

    monkeypatch.setattr(check_complexipy, 'run_process', fake_run)

    findings, native_rc = check_complexipy.collect_findings(
        tmp_path, ('src',), 15
    )

    assert findings == {}
    assert native_rc == 0
    assert len(captured_commands) == 1
    cmd = captured_commands[0]
    cache_arg = Path(cmd[cmd.index('--cache-dir') + 1])
    output_arg = Path(cmd[cmd.index('--output') + 1])
    assert cache_arg.parent == output_arg.parent
    assert not (tmp_path / '.complexipy_cache').exists()


def test_write_baseline_refuses_growth_and_allows_pruning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    baseline = tmp_path / '.bandit-baseline.json'
    kept = check_bandit.BanditIdentity('src/a.py', 'B603', 'run', 'call')
    extra = check_bandit.BanditIdentity('src/b.py', 'B602', 'sh', 'shell')
    initial_payload = json.dumps(
        {'version': 1, 'entries': [kept.to_record(1)]}, indent=2
    )
    baseline.write_text(initial_payload + '\n', encoding='utf-8')
    monkeypatch.chdir(tmp_path)

    monkeypatch.setattr(
        check_bandit,
        'collect_findings',
        lambda *_args: (Counter({kept: 1, extra: 1}), 1),
    )
    rc_grow = check_bandit.main(['--write-baseline'])
    err = capsys.readouterr().err
    assert rc_grow == 1
    assert 'refuses to grow an existing baseline' in err
    assert baseline.read_text(encoding='utf-8') == initial_payload + '\n'

    monkeypatch.setattr(
        check_bandit, 'collect_findings', lambda *_args: (Counter(), 0)
    )
    rc_prune = check_bandit.main(['--write-baseline'])
    assert rc_prune == 0
    assert json.loads(baseline.read_text(encoding='utf-8')) == {
        'version': 1,
        'entries': [],
    }


def test_complexipy_write_baseline_refuses_cap_growth(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    baseline = tmp_path / '.complexipy-baseline.json'
    fn_id = check_complexipy.ComplexityIdentity('src/a.py', 'heavy')
    original = json.dumps(
        {
            'version': 1,
            'entries': [
                check_complexipy.ComplexityRecord(1, 16).to_entry(fn_id)
            ],
        },
        indent=2,
    )
    baseline.write_text(original + '\n', encoding='utf-8')
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        check_complexipy,
        'collect_findings',
        lambda *_args: (
            {fn_id: check_complexipy.ComplexityRecord(1, 18)},
            1,
        ),
    )

    rc = check_complexipy.main(['--write-baseline'])

    err = capsys.readouterr().err
    assert rc == 1
    assert '+ GREW: src/a.py::heavy (complexity=18 > baselined 16)' in err
    assert baseline.read_text(encoding='utf-8') == original + '\n'


def _write_json(path: Path, payload: object) -> None:
    path.write_text(json.dumps(payload, indent=2) + '\n', encoding='utf-8')


def _seed_baseline_repo(tmp_path: Path) -> None:
    initialize_git_repository(tmp_path)
    _write_json(
        tmp_path / '.ruff-strict-baseline.json',
        {
            'version': 1,
            'entries': [
                {
                    'path': 'src/a.py',
                    'code': 'N818',
                    'symbol': 'OldExc',
                    'message': 'missing Error',
                    'count': 1,
                }
            ],
        },
    )
    _write_json(
        tmp_path / '.complexipy-baseline.json',
        {
            'version': 1,
            'entries': [
                {
                    'path': 'src/a.py',
                    'function': 'heavy',
                    'count': 1,
                    'max_complexity': 17,
                }
            ],
        },
    )
    _write_json(
        tmp_path / '.vulture-baseline.json',
        {'version': 1, 'entries': []},
    )
    _write_json(
        tmp_path / '.bandit-baseline.json',
        {'version': 1, 'entries': []},
    )
    _write_json(
        tmp_path / '.gitleaks-history-baseline.json',
        [{'Fingerprint': 'abc123:file.md:rule:1'}],
    )


def test_baseline_ratchet_allows_initial_adoption_and_shrink(
    tmp_path: Path,
) -> None:
    _seed_baseline_repo(tmp_path)
    assert check_baseline_ratchet.check_local(tmp_path) == []

    run_git(
        tmp_path,
        'add',
        '--',
        '.ruff-strict-baseline.json',
        '.complexipy-baseline.json',
        '.vulture-baseline.json',
        '.bandit-baseline.json',
        '.gitleaks-history-baseline.json',
    )
    run_git(tmp_path, 'commit', '--quiet', '-m', 'chore: adopt baselines')
    assert check_baseline_ratchet.check_local(tmp_path) == []

    _write_json(
        tmp_path / '.complexipy-baseline.json',
        {
            'version': 1,
            'entries': [
                {
                    'path': 'src/a.py',
                    'function': 'heavy',
                    'count': 1,
                    'max_complexity': 16,
                }
            ],
        },
    )
    _write_json(
        tmp_path / '.ruff-strict-baseline.json',
        {'version': 1, 'entries': []},
    )
    assert check_baseline_ratchet.check_local(tmp_path) == []


def test_baseline_ratchet_blocks_growth_replacement_and_partial_stage(
    tmp_path: Path,
) -> None:
    _seed_baseline_repo(tmp_path)
    run_git(tmp_path, 'add', '--', '.')
    run_git(tmp_path, 'commit', '--quiet', '-m', 'chore: adopt baselines')

    original_ruff = (tmp_path / '.ruff-strict-baseline.json').read_text(
        encoding='utf-8'
    )
    _write_json(
        tmp_path / '.ruff-strict-baseline.json',
        {
            'version': 1,
            'entries': [
                {
                    'path': 'src/b.py',
                    'code': 'N818',
                    'symbol': 'NewExc',
                    'message': 'missing Error',
                    'count': 1,
                }
            ],
        },
    )
    run_git(tmp_path, 'add', '--', '.ruff-strict-baseline.json')
    (tmp_path / '.ruff-strict-baseline.json').write_text(
        original_ruff, encoding='utf-8'
    )

    _write_json(
        tmp_path / '.complexipy-baseline.json',
        {
            'version': 1,
            'entries': [
                {
                    'path': 'src/a.py',
                    'function': 'heavy',
                    'count': 1,
                    'max_complexity': 19,
                }
            ],
        },
    )
    _write_json(
        tmp_path / '.gitleaks-history-baseline.json',
        [
            {'Fingerprint': 'abc123:file.md:rule:1'},
            {'Fingerprint': 'def456:other.md:rule:2'},
        ],
    )

    violations = check_baseline_ratchet.check_local(tmp_path)

    joined = '\n'.join(violations)
    assert '+ ADDED (1): .ruff-strict-baseline.json (HEAD..staged)' in joined
    assert '+ CAP_GREW (max_complexity 17 -> 19)' in joined
    assert 'def456:other.md:rule:2' in joined


def test_baseline_ratchet_catches_committed_growth_and_reintroduction(
    tmp_path: Path,
) -> None:
    initialize_git_repository(tmp_path)
    (tmp_path / 'README.md').write_text('init\n', encoding='utf-8')
    run_git(tmp_path, 'add', '--', 'README.md')
    run_git(tmp_path, 'commit', '--quiet', '-m', 'chore: base')
    base_sha = run_git(tmp_path, 'rev-parse', 'HEAD').stdout.strip()

    _seed_baseline_repo(tmp_path)
    run_git(tmp_path, 'add', '--', '.')
    run_git(tmp_path, 'commit', '--quiet', '-m', 'chore: adopt baselines')

    _write_json(
        tmp_path / '.bandit-baseline.json',
        {
            'version': 1,
            'entries': [
                {
                    'path': 'src/app.py',
                    'code': 'B602',
                    'symbol': 'run',
                    'message': 'shell',
                    'count': 1,
                }
            ],
        },
    )
    run_git(tmp_path, 'add', '--', '.bandit-baseline.json')
    run_git(tmp_path, 'commit', '--quiet', '-m', 'chore: sneak bandit debt')

    local_violations = check_baseline_ratchet.check_local(tmp_path)
    range_violations = check_baseline_ratchet.check_range(
        tmp_path, f'{base_sha}..HEAD'
    )
    assert any(
        '+ ADDED (1): .bandit-baseline.json' in item
        for item in local_violations
    )
    assert any(
        '+ ADDED (1): .bandit-baseline.json' in item
        for item in range_violations
    )

    (tmp_path / '.bandit-baseline.json').unlink()
    run_git(tmp_path, 'add', '--update')
    assert any(
        'baseline file removed' in item
        for item in check_baseline_ratchet.check_local(tmp_path)
    )
    run_git(tmp_path, 'commit', '--quiet', '-m', 'chore: remove baseline')

    _write_json(
        tmp_path / '.bandit-baseline.json', {'version': 1, 'entries': []}
    )
    assert any(
        'reintroduced after historical removal' in item
        for item in check_baseline_ratchet.check_local(tmp_path)
    )


def test_baseline_ratchet_fails_closed_outside_git_repo(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)

    rc = check_baseline_ratchet.main([])

    assert rc == 2
    assert 'ERROR [BASELINE_RATCHET]' in capsys.readouterr().err


def test_print_lint_policy_detects_script_hook_and_tool_config_tampering(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo_root = Path(__file__).parents[2]
    for filename in ('.pre-commit-config.yaml', 'pyproject.toml'):
        (tmp_path / filename).write_text(
            (repo_root / filename).read_text(encoding='utf-8'),
            encoding='utf-8',
        )
    monkeypatch.setattr(
        print_lint_policy,
        '_run_ruff_settings',
        lambda _root, cfg, anchor, select=None: (
            f'cfg={cfg} anchor={anchor} select={select}'
        ),
    )

    baseline_text = print_lint_policy.render_effective_policy(tmp_path)
    assert 'select=PT,B011' in baseline_text
    assert '"max_complexity": 15' in baseline_text
    assert '"min_confidence": 60' in baseline_text
    assert '"--ignore-nosec"' in baseline_text

    monkeypatch.setattr(check_ruff_strict, 'TEST_SELECT_RULES', 'B011')
    dropped_pt = print_lint_policy.render_effective_policy(tmp_path)
    assert dropped_pt != baseline_text
    assert 'select=B011' in dropped_pt
    monkeypatch.setattr(check_ruff_strict, 'TEST_SELECT_RULES', 'PT,B011')

    original_bandit_cmd = check_bandit.build_command
    monkeypatch.setattr(
        check_bandit,
        'build_command',
        lambda paths: [*original_bandit_cmd(paths), '-s', 'B602'],
    )
    skipped_b602 = print_lint_policy.render_effective_policy(tmp_path)
    assert skipped_b602 != baseline_text
    assert '"B602"' in skipped_b602
    monkeypatch.setattr(check_bandit, 'build_command', original_bandit_cmd)

    hook_file = tmp_path / '.pre-commit-config.yaml'
    hook_file.write_text(
        hook_file.read_text(encoding='utf-8').replace(
            'scripts/check_complexipy.py',
            'scripts/check_complexipy.py --max-complexity 25',
        ),
        encoding='utf-8',
    )
    raised_hook = print_lint_policy.render_effective_policy(tmp_path)
    assert '"max_complexity": 25' in raised_hook
    assert raised_hook != baseline_text

    (tmp_path / '.bandit').write_text(
        '[bandit]\nskips: B602\n', encoding='utf-8'
    )
    with_bandit_ini = print_lint_policy.render_effective_policy(tmp_path)
    assert '".bandit": true' in with_bandit_ini

    hook_file.write_text('repos: []\n', encoding='utf-8')
    with pytest.raises(
        print_lint_policy.PolicyPrintError,
        match='missing required hook',
    ):
        print_lint_policy.render_effective_policy(tmp_path)
