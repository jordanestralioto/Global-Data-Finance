#!/usr/bin/env python3
"""Print the unified effective policy for all strict lint and security gates.

Combines Ruff's effective resolved settings (strict config on ``src`` and test
rules on ``tests``) with the resolved commands, thresholds, paths, hook stages,
and tool-config presence for ``ruff-policy``, ``ruff-strict``, ``complexipy``,
``vulture``, ``bandit``, and ``baseline-ratchet``.

Intended to be invoked through ``scripts/check_lint_policy.py`` and compared
against ``.lint-policy.snapshot``. Exits 0 on success and 2 on any missing
configuration, hook, or tool failure.
"""

from __future__ import annotations

import argparse
import json
import sys
import tomllib
from collections.abc import Sequence
from pathlib import Path

if __package__ in {None, ''}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import (
    check_bandit,
    check_baseline_ratchet,
    check_complexipy,
    check_ruff_policy,
    check_ruff_strict,
    check_vulture,
)
from scripts.precommit_hook_parser import (
    HookParseError,
    parse_hook,
    script_argv,
)
from scripts.process_runner import ProcessRunnerError, run_process

TAG = '[LINT_POLICY]'
PRE_COMMIT_CONFIG = '.pre-commit-config.yaml'
PYPROJECT_TOML = 'pyproject.toml'
SRC_ANCHOR = 'src/globaldatafinance/__init__.py'
TEST_ANCHOR = 'tests/conftest.py'
WATCHED_PYPROJECT_TOOLS: tuple[str, ...] = ('bandit', 'complexipy', 'vulture')
WATCHED_ROOT_CONFIGS: tuple[str, ...] = (
    '.bandit',
    'bandit.yaml',
    'bandit.yml',
    '.complexipy.toml',
    'complexipy.toml',
)


class PolicyPrintError(RuntimeError):
    """Raised when the effective gate policy cannot be assembled."""


def _parse_args(
    parser: argparse.ArgumentParser,
    argv: Sequence[str],
    hook_id: str,
) -> argparse.Namespace:
    """Parse hook CLI arguments via a gate's own argparse parser."""
    try:
        return parser.parse_args(list(argv))
    except SystemExit as err:
        raise PolicyPrintError(
            f'invalid CLI arguments for hook {hook_id!r}: {list(argv)!r}'
        ) from err


def _run_ruff_settings(
    root: Path,
    config_rel: str,
    anchor: str,
    *,
    select: str | None = None,
) -> str:
    """Run ``ruff check --show-settings`` and return stdout."""
    command = [
        'uv',
        'run',
        '--locked',
        '--no-sync',
        'ruff',
        'check',
        '--config',
        config_rel,
    ]
    if select is not None:
        command.extend(['--select', select])
    command.extend(['--show-settings', anchor])
    try:
        result = run_process(
            command, cwd=root, check=False, encoding_errors='replace'
        )
    except ProcessRunnerError as err:
        raise PolicyPrintError(f'cannot run ruff: {err}') from err
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip()
        raise PolicyPrintError(f'ruff exited {result.returncode}: {detail}')
    return result.stdout.rstrip()


def _load_tool_configs(root: Path) -> dict[str, object]:
    """Snapshot pyproject tool sections and root config file presence."""
    pyproject_path = root / PYPROJECT_TOML
    try:
        with pyproject_path.open('rb') as handle:
            data = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as err:
        raise PolicyPrintError(f'cannot read {pyproject_path}: {err}') from err
    tool_table = data.get('tool', {})
    if not isinstance(tool_table, dict):
        raise PolicyPrintError('[tool] in pyproject.toml must be a table')
    return {
        'pyproject_tool_sections': {
            name: tool_table.get(name) for name in WATCHED_PYPROJECT_TOOLS
        },
        'root_config_files': {
            name: (root / name).exists() for name in WATCHED_ROOT_CONFIGS
        },
    }


def _ruff_policy_section(content: str) -> dict[str, object]:
    """Resolve effective policy metadata for the ``ruff-policy`` hook."""
    hook = parse_hook(content, 'ruff-policy')
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument(
        '--profile', choices=check_ruff_policy.PROFILE_NAMES, default='all'
    )
    args = _parse_args(
        parser,
        script_argv(hook, 'scripts/check_ruff_policy.py'),
        'ruff-policy',
    )
    return {
        'commands': [
            list(cmd)
            for cmd in check_ruff_policy.build_profile_commands(args.profile)
        ],
        'hook': hook.to_snapshot(),
        'profile': args.profile,
    }


def _ruff_strict_section(content: str) -> tuple[dict[str, object], str]:
    """Resolve effective policy for ``ruff-strict`` and return config path."""
    hook = parse_hook(content, 'ruff-strict')
    args = _parse_args(
        check_ruff_strict.build_parser(),
        script_argv(hook, 'scripts/check_ruff_strict.py'),
        'ruff-strict',
    )
    config_rel = args.config.as_posix()
    section: dict[str, object] = {
        'baseline': args.baseline.as_posix(),
        'commands': [
            list(cmd)
            for cmd in check_ruff_strict.build_scan_commands(config_rel)
        ],
        'config': config_rel,
        'hook': hook.to_snapshot(),
        'test_select_rules': check_ruff_strict.TEST_SELECT_RULES,
    }
    return section, config_rel


def _complexipy_section(content: str) -> dict[str, object]:
    """Resolve effective policy metadata for the ``complexipy`` hook."""
    hook = parse_hook(content, 'complexipy')
    args = _parse_args(
        check_complexipy.build_parser(),
        script_argv(hook, 'scripts/check_complexipy.py'),
        'complexipy',
    )
    return {
        'baseline': args.baseline.as_posix(),
        'command': check_complexipy.build_command(
            args.paths, args.max_complexity
        ),
        'hook': hook.to_snapshot(),
        'max_complexity': args.max_complexity,
        'paths': list(args.paths),
    }


def _vulture_section(content: str) -> dict[str, object]:
    """Resolve effective policy metadata for the ``vulture`` hook."""
    hook = parse_hook(content, 'vulture')
    args = _parse_args(
        check_vulture.build_parser(),
        script_argv(hook, 'scripts/check_vulture.py'),
        'vulture',
    )
    return {
        'baseline': args.baseline.as_posix(),
        'command': check_vulture.build_command(
            args.paths, args.min_confidence
        ),
        'hook': hook.to_snapshot(),
        'min_confidence': args.min_confidence,
        'paths': list(args.paths),
    }


def _bandit_section(content: str) -> dict[str, object]:
    """Resolve effective policy metadata for the ``bandit`` hook."""
    hook = parse_hook(content, 'bandit')
    args = _parse_args(
        check_bandit.build_parser(),
        script_argv(hook, 'scripts/check_bandit.py'),
        'bandit',
    )
    return {
        'baseline': args.baseline.as_posix(),
        'command': check_bandit.build_command(args.paths),
        'hook': hook.to_snapshot(),
        'paths': list(args.paths),
    }


def _ratchet_section(content: str) -> dict[str, object]:
    """Resolve effective policy metadata for ``baseline-ratchet``."""
    hook = parse_hook(content, 'baseline-ratchet')
    _parse_args(
        check_baseline_ratchet.build_parser(),
        script_argv(hook, 'scripts/check_baseline_ratchet.py'),
        'baseline-ratchet',
    )
    return {
        'baselines': [
            {'kind': spec.kind, 'path': spec.path}
            for spec in check_baseline_ratchet.DEFAULT_BASELINES
        ],
        'hook': hook.to_snapshot(),
    }


def render_effective_policy(root: Path) -> str:
    """Assemble the complete normalized effective lint-policy text."""
    config_file = root / PRE_COMMIT_CONFIG
    try:
        pre_commit_text = config_file.read_text(encoding='utf-8')
    except (OSError, UnicodeDecodeError) as err:
        raise PolicyPrintError(f'cannot read {config_file}: {err}') from err
    try:
        ruff_strict_data, strict_config = _ruff_strict_section(pre_commit_text)
        gates_payload = {
            'bandit': _bandit_section(pre_commit_text),
            'baseline-ratchet': _ratchet_section(pre_commit_text),
            'complexipy': _complexipy_section(pre_commit_text),
            'ruff-policy': _ruff_policy_section(pre_commit_text),
            'ruff-strict': ruff_strict_data,
            'tool_configs': _load_tool_configs(root),
            'vulture': _vulture_section(pre_commit_text),
        }
    except HookParseError as err:
        raise PolicyPrintError(str(err)) from err
    ruff_src = _run_ruff_settings(root, strict_config, SRC_ANCHOR)
    ruff_tests = _run_ruff_settings(
        root,
        strict_config,
        TEST_ANCHOR,
        select=check_ruff_strict.TEST_SELECT_RULES,
    )
    gates_json = json.dumps(gates_payload, indent=2, sort_keys=True)
    return (
        f'{ruff_src}\n\n'
        '=== Effective Test Lint Settings (tests) ===\n'
        f'{ruff_tests}\n\n'
        '=== Effective Gate Policies ===\n'
        f'{gates_json}\n'
    )


def main() -> int:
    """Print the effective policy for all strict quality gates."""
    try:
        output = render_effective_policy(Path.cwd())
    except PolicyPrintError as err:
        sys.stderr.write(f'ERROR {TAG}: {err}\n')
        return 2
    sys.stdout.write(output)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
