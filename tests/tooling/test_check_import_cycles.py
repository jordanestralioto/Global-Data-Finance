"""Tests for the repository import-cycle checker."""

from __future__ import annotations

import grimp
import pytest

from scripts import check_import_cycles as checker


def make_graph(
    edges: list[tuple[str, str]],
    *,
    modules: list[str] | None = None,
) -> grimp.ImportGraph:
    """Build a small import graph for a behavior-focused test."""
    graph = grimp.ImportGraph()
    for module in modules or []:
        graph.add_module(module)
    for importer, imported in edges:
        graph.add_import(importer=importer, imported=imported)
    return graph


@pytest.mark.unit
def test_find_cycles_returns_empty_for_acyclic_graph() -> None:
    """An acyclic graph has no strongly connected components."""
    graph = make_graph([('a', 'b'), ('b', 'c')])

    assert checker.find_cycles(graph) == []


@pytest.mark.unit
def test_find_cycles_finds_two_module_cycle() -> None:
    """A mutual import is reported as one component."""
    graph = make_graph([('a', 'b'), ('b', 'a')])

    assert checker.find_cycles(graph) == [['a', 'b']]


@pytest.mark.unit
def test_find_cycles_finds_three_module_component_with_extra_edges() -> None:
    """A component remains one cycle when it has a tail and an extra edge."""
    graph = make_graph(
        [
            ('a', 'b'),
            ('b', 'c'),
            ('c', 'a'),
            ('c', 'b'),
            ('c', 'tail'),
        ]
    )

    assert checker.find_cycles(graph) == [['a', 'b', 'c']]


@pytest.mark.unit
def test_find_cycles_reports_self_loop() -> None:
    """A self-import is reported as a singleton cycle."""
    graph = make_graph([('a', 'a')])

    assert checker.find_cycles(graph) == [['a']]


@pytest.mark.unit
def test_find_cycles_reports_multiple_components() -> None:
    """Disconnected strongly connected components remain separate cycles."""
    graph = make_graph(
        [('a', 'b'), ('b', 'a'), ('c', 'd'), ('d', 'e'), ('e', 'c')]
    )

    assert checker.find_cycles(graph) == [['a', 'b'], ['c', 'd', 'e']]


@pytest.mark.unit
def test_find_cycles_handles_deep_cycle_without_recursion() -> None:
    """Deep graphs are processed iteratively instead of via recursion."""
    module_count = 1_500
    graph = make_graph(
        [
            (
                f'module_{index}',
                f'module_{(index + 1) % module_count}',
            )
            for index in range(module_count)
        ]
    )

    cycles = checker.find_cycles(graph)

    assert len(cycles) == 1
    assert len(cycles[0]) == module_count
    assert cycles[0][0] == 'module_0'


@pytest.mark.unit
def test_main_returns_failure_and_line_details_for_cycle(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The executable hook fails and reports the import locations."""
    graph = grimp.ImportGraph()
    graph.add_import(
        importer='globaldatafinance.a',
        imported='globaldatafinance.b',
        line_number=7,
        line_contents='from . import b',
    )
    graph.add_import(
        importer='globaldatafinance.b',
        imported='globaldatafinance.a',
        line_number=11,
        line_contents='from . import a',
    )
    monkeypatch.setattr(
        checker.grimp, 'build_graph', lambda *_args, **_kwargs: graph
    )

    assert checker.main() == 1

    error = capsys.readouterr().err
    assert 'globaldatafinance.a -> globaldatafinance.b (line 7)' in error
    assert 'globaldatafinance.b -> globaldatafinance.a (line 11)' in error


@pytest.mark.unit
@pytest.mark.parametrize('subpackage', ['utils', 'utils.paths'])
def test_main_rejects_cycles_through_package_initializers(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    subpackage: str,
) -> None:
    """Importing a submodule also depends on its package initializers."""
    config = 'globaldatafinance.core.logging_config'
    utilities = 'globaldatafinance.core.utils'
    files = f'{utilities}.files'
    safety = f'globaldatafinance.core.{subpackage}.path_safety'
    graph = make_graph(
        [(utilities, files), (files, config)],
        modules=[utilities, safety.rpartition('.')[0], safety],
    )
    graph.add_import(
        importer=config,
        imported=safety,
        line_number=7,
        line_contents='from .utils.path_safety import validate',
    )
    monkeypatch.setattr(
        checker.grimp, 'build_graph', lambda *_args, **_kwargs: graph
    )

    assert checker.main() == 1

    error = capsys.readouterr().err
    assert f'{config} -> {utilities} (line 7)' in error
    assert 'package initialization' in error


@pytest.mark.unit
def test_main_accepts_exports_and_imports_within_initialized_packages(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An ancestor already being initialized is not a new dependency."""
    package = 'globaldatafinance.core'
    graph = make_graph(
        [
            ('globaldatafinance', f'{package}.logging_config'),
            (package, f'{package}.logging_config'),
            (f'{package}.logging_config', f'{package}.utils.path_safety'),
            (f'{package}.utils', f'{package}.utils.files'),
            (f'{package}.utils.files', f'{package}.utils.path_safety'),
        ],
        modules=[package],
    )
    monkeypatch.setattr(
        checker.grimp, 'build_graph', lambda *_args, **_kwargs: graph
    )

    assert checker.main() == 0
    assert capsys.readouterr().err == ''
