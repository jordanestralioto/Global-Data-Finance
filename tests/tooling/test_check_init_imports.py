"""Tests for the package-initializer import gate."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

HOOK_PATH = (
    Path(__file__).resolve().parents[2] / 'scripts' / 'check-init-imports.py'
)
BASE_TREE = {
    'pkg/__init__.py': '',
    'pkg/core/__init__.py': '',
    'pkg/core/models.py': 'class Result:\n    """Owned by core."""\n',
    'pkg/app/__init__.py': '',
    'pkg/app/facade.py': 'class Facade:\n    """Owned by app."""\n',
}
APP_INIT = 'pkg/app/__init__.py'
FOREIGN_FACADE = (
    'from ..core.models import Result\n\n\n'
    'class Facade:\n    """Owned by app."""\n'
)
LAUNDERED_RESULT = [
    (
        APP_INIT,
        1,
        'pkg.app re-exports Result from pkg.core.models through '
        'pkg.app.facade',
    )
]

pytestmark = pytest.mark.unit


def load_checker() -> ModuleType:
    """Load the hook module from its executable script path."""
    spec = importlib.util.spec_from_file_location(
        'check_init_imports', HOOK_PATH
    )
    if spec is None or spec.loader is None:
        raise AssertionError(f'Unable to load checker from {HOOK_PATH}')

    module = importlib.util.module_from_spec(spec)
    # Dataclasses resolve postponed annotations through sys.modules.
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(spec.name, None)
    return module


@pytest.fixture(scope='module')
def checker() -> Any:
    """Return the loaded initializer import checker module."""
    return load_checker()


def write_tree(root: Path, overrides: dict[str, str]) -> Path:
    """Write the base package tree with overrides and return its src root."""
    source_root = root / 'src'
    for relative, content in {**BASE_TREE, **overrides}.items():
        path = source_root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding='utf-8')
    return source_root


def reported(
    checker: Any, root: Path, overrides: dict[str, str]
) -> list[tuple[str, int, str]]:
    """Return each violation as its relative path, line, and message."""
    source_root = write_tree(root, overrides)
    return [
        (
            violation.path.relative_to(source_root).as_posix(),
            violation.line,
            violation.message,
        )
        for violation in checker.find_violations(source_root, 'pkg')
    ]


@pytest.mark.parametrize(
    ('overrides', 'expected'),
    [
        pytest.param(
            {APP_INIT: 'from ..core.models import Result\n'},
            [
                (
                    APP_INIT,
                    1,
                    'pkg.app imports pkg.core.models, which is outside its '
                    'package',
                )
            ],
            id='parent-relative-import',
        ),
        pytest.param(
            {APP_INIT: 'from pkg.core.models import Result\n'},
            [
                (
                    APP_INIT,
                    1,
                    'pkg.app imports pkg.core.models, which is outside its '
                    'package',
                )
            ],
            id='absolute-sibling-import',
        ),
        pytest.param(
            {APP_INIT: 'import json\n'},
            [
                (
                    APP_INIT,
                    1,
                    'pkg.app imports json, which is outside its package',
                )
            ],
            id='standard-library-import',
        ),
        pytest.param(
            {
                APP_INIT: (
                    'def load():\n'
                    '    from ..core import models\n'
                    '    return models\n'
                )
            },
            [
                (
                    APP_INIT,
                    2,
                    'pkg.app imports pkg.core, which is outside its package',
                )
            ],
            id='deferred-import',
        ),
        pytest.param(
            {
                'pkg/app/facade.py': FOREIGN_FACADE,
                APP_INIT: 'from .facade import Facade, Result\n',
            },
            LAUNDERED_RESULT,
            id='laundered-through-a-submodule',
        ),
        pytest.param(
            {
                'pkg/app/types.py': 'from ..core.models import Result\n',
                'pkg/app/facade.py': 'from .types import Result\n',
                APP_INIT: 'from .facade import Result\n',
            },
            LAUNDERED_RESULT,
            id='laundered-through-two-submodules',
        ),
        pytest.param(
            {
                'pkg/app/facade.py': 'import json as codec\n',
                APP_INIT: 'from .facade import codec\n',
            },
            [
                (
                    APP_INIT,
                    1,
                    'pkg.app re-exports codec from json through '
                    'pkg.app.facade',
                )
            ],
            id='laundered-module-alias',
        ),
        pytest.param(
            {
                'pkg/app/facade.py': (
                    'from ..core.models import Result\n\n'
                    'names = [Result for Result in range(2)]\n'
                ),
                APP_INIT: 'from .facade import Result\n',
            },
            LAUNDERED_RESULT,
            id='comprehension-variable-is-not-a-definition',
        ),
        pytest.param(
            {
                'pkg/app/facade.py': (
                    'from ..core.models import Result\n\nResult: object\n'
                ),
                APP_INIT: 'from .facade import Result\n',
            },
            LAUNDERED_RESULT,
            id='annotation-without-value-is-not-a-definition',
        ),
        pytest.param(
            {
                'pkg/app/facade.py': (
                    'from ..core.models import Result\n\n'
                    'build = lambda: (Result := 1)\n'
                ),
                APP_INIT: 'from .facade import Result\n',
            },
            LAUNDERED_RESULT,
            id='walrus-in-a-lambda-body-is-not-a-definition',
        ),
        pytest.param(
            {
                'pkg/app/facade.py': (
                    'from ..core.models import Result\n\n'
                    'build = lambda: [(Result := i) for i in range(2)]\n'
                ),
                APP_INIT: 'from .facade import Result\n',
            },
            LAUNDERED_RESULT,
            id='comprehension-in-a-lambda-body-is-not-a-definition',
        ),
        pytest.param(
            {APP_INIT: 'from .facade import *\n'},
            [
                (
                    APP_INIT,
                    1,
                    'pkg.app star-imports pkg.app.facade; list each exported '
                    'name',
                )
            ],
            id='star-import',
        ),
        pytest.param(
            {APP_INIT: 'from .facade import Missing\n'},
            [
                (
                    APP_INIT,
                    1,
                    'pkg.app exports Missing from pkg.app.facade, but '
                    'pkg.app.facade does not define Missing',
                )
            ],
            id='undefined-name',
        ),
        pytest.param(
            {'pkg/__init__.py': 'from .. import sibling\n'},
            [
                (
                    'pkg/__init__.py',
                    1,
                    'in pkg, a relative import climbs above the top-level '
                    'package',
                )
            ],
            id='relative-import-above-the-top-package',
        ),
    ],
)
def test_initializer_rejects_names_owned_outside_its_package(
    checker: Any,
    tmp_path: Path,
    overrides: dict[str, str],
    expected: list[tuple[str, int, str]],
) -> None:
    """Imports that leave the package are reported, even when laundered."""
    assert reported(checker, tmp_path, overrides) == expected


@pytest.mark.parametrize(
    'overrides',
    [
        pytest.param(
            {
                'pkg/app/sub/__init__.py': 'from .widget import Widget\n',
                'pkg/app/sub/widget.py': (
                    'class Widget:\n    """Owned by sub."""\n'
                ),
                APP_INIT: (
                    'from __future__ import annotations\n\n'
                    'from . import facade\n'
                    'from .facade import Facade\n'
                    'from .sub import Widget\n'
                ),
            },
            id='own-modules-and-subpackages',
        ),
        pytest.param(
            {'pkg/__init__.py': 'from .core.models import Result\n'},
            id='root-exports-a-deep-descendant',
        ),
        pytest.param(
            {
                'pkg/app/facade.py': (
                    'from ..core.models import Result\n\n\n'
                    'class Result(Result):\n    """Owned by app."""\n'
                ),
                APP_INIT: 'from .facade import Result\n',
            },
            id='local-definition-replaces-the-import',
        ),
        pytest.param(
            {
                'pkg/app/facade.py': (
                    'from ..core.models import Result\n\nResult: int = 1\n'
                ),
                APP_INIT: 'from .facade import Result\n',
            },
            id='annotated-assignment-defines-the-name',
        ),
        pytest.param(
            {
                'pkg/app/facade.py': (
                    'from ..core.models import Result\n\n'
                    'names = [(Result := 1) for _ in range(2)]\n'
                ),
                APP_INIT: 'from .facade import Result\n',
            },
            id='walrus-in-a-comprehension-defines-the-name',
        ),
        pytest.param(
            {
                'pkg/app/facade.py': (
                    'from ..core.models import Result\n\n'
                    'build = lambda value=(Result := 1): value\n'
                ),
                APP_INIT: 'from .facade import Result\n',
            },
            id='walrus-in-a-lambda-default-defines-the-name',
        ),
        pytest.param(
            {'pkg/app/.cache/__init__.py': 'import json\n'},
            id='non-importable-directory',
        ),
    ],
)
def test_initializer_accepts_names_defined_inside_its_package(
    checker: Any, tmp_path: Path, overrides: dict[str, str]
) -> None:
    """Exports owned by the package or its descendants pass."""
    assert reported(checker, tmp_path, overrides) == []


def test_main_passes_for_the_current_package(
    checker: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    """The product package keeps every initializer inside its package."""
    assert checker.main() == 0

    output = capsys.readouterr().out
    assert 'package initializers export only their own modules' in output


def test_main_reports_the_location_and_the_fix(
    checker: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The hook fails with a repository-relative location and guidance."""
    source_root = write_tree(
        tmp_path, {APP_INIT: 'from ..core.models import Result\n'}
    )
    monkeypatch.setattr(checker, 'SOURCE_ROOT', source_root)
    monkeypatch.setattr(checker, 'PACKAGE', 'pkg')

    assert checker.main() == 1

    error = capsys.readouterr().err
    assert (
        'src/pkg/app/__init__.py:1: pkg.app imports pkg.core.models' in error
    )
    assert 'exports only names defined inside its own package' in error


def test_main_fails_when_no_initializer_is_found(
    checker: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A moved package cannot turn the gate into a silent pass."""
    monkeypatch.setattr(checker, 'SOURCE_ROOT', tmp_path / 'src')
    monkeypatch.setattr(checker, 'PACKAGE', 'pkg')

    assert checker.main() == 1

    assert 'No package initializer found' in capsys.readouterr().err
