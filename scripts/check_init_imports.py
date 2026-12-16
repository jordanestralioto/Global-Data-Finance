#!/usr/bin/env python3
"""Fail when a package initializer exports a name owned by another package.

An ``__init__.py`` lists the public names of its own package. Importing from a
parent or sibling package turns it into a forwarding module for code that
another package owns, as ``from ...brazil.cvm.ingestion.models import
DownloadResultCVM`` did in ``application/cvm_docs/__init__.py``. The
import-linter layers allow that import and it creates no cycle, so neither of
the other import gates rejects it.

Every import in an initializer must resolve inside the initializer's package,
and so must the definition behind each imported name: taking a foreign name
from a submodule that only imported it hides the same dependency, so import
bindings are followed through plain modules. A subpackage is not followed,
because its own initializer is held to this rule. Only ``__future__`` is
exempt. Dynamic imports, aliases made by assignment, and names created at
runtime are outside this static check.
"""

from __future__ import annotations

import ast
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

PACKAGE = 'globaldatafinance'
SOURCE_ROOT = Path(__file__).resolve().parents[1] / 'src'
EXEMPT_MODULES = frozenset({'__future__'})
_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
_BRANCHES = (ast.If, ast.While, ast.Try, ast.TryStar, ast.Match)


class _UnresolvedImportError(Exception):
    """Raised when an imported name cannot be traced statically."""


@dataclass(frozen=True)
class Violation:
    """One initializer import that reaches outside its package."""

    path: Path
    line: int
    message: str


@dataclass(frozen=True)
class _Binding:
    """Where one module-level name comes from.

    ``module`` is ``None`` when the module defines the name itself. Otherwise
    the name is imported from ``module``: ``attribute`` is the name read from
    it, or ``None`` when the module object itself is bound.
    """

    module: str | None
    attribute: str | None = None


_DEFINED_HERE = _Binding(None)


class _SourceTree:
    """Modules below one source root, each parsed at most once."""

    def __init__(self, source_root: Path) -> None:
        self._root = source_root
        self._parsed: dict[Path, ast.Module] = {}

    def locate(self, module: str) -> Path | None:
        """Return a module's file, or its directory for a namespace package."""
        base = self._root.joinpath(*module.split('.'))
        for candidate in (base / '__init__.py', base.with_suffix('.py')):
            if candidate.is_file():
                return candidate
        return base if base.is_dir() else None

    def parse(self, path: Path) -> ast.Module:
        """Return the syntax tree of one Python file."""
        if path not in self._parsed:
            self._parsed[path] = ast.parse(
                path.read_bytes(), filename=str(path)
            )
        return self._parsed[path]


def _is_inside(module: str, package: str) -> bool:
    """Return whether a module is the package itself or one of its modules."""
    return module == package or module.startswith(f'{package}.')


def _absolute_from(context: str, node: ast.ImportFrom) -> str:
    """Return the absolute name of the module that a ``from`` import reads.

    Args:
        context: Package that relative imports start from: the package itself
            for an ``__init__.py``, the parent package for a plain module.
        node: The ``from`` import statement.

    Raises:
        _UnresolvedImportError: The import climbs above the top package.
    """
    if node.level == 0:
        return node.module or ''
    parts = context.split('.') if context else []
    if node.level > len(parts):
        raise _UnresolvedImportError(
            'a relative import climbs above the top-level package'
        )
    base = '.'.join(parts[: len(parts) - node.level + 1])
    return f'{base}.{node.module}' if node.module else base


def _module_level(body: list[ast.stmt]) -> Iterator[ast.stmt]:
    """Yield the statements that run at module level, in source order."""
    for statement in body:
        yield statement
        if isinstance(statement, _SCOPES):
            continue
        for child in ast.iter_child_nodes(statement):
            if isinstance(child, ast.stmt):
                yield from _module_level([child])
            elif isinstance(child, (ast.ExceptHandler, ast.match_case)):
                yield from _module_level(child.body)


def _plain_import_binding(statement: ast.Import, name: str) -> _Binding | None:
    """Return the binding ``import a.b [as c]`` makes for ``name``, if any."""
    for alias in statement.names:
        if alias.asname == name:
            return _Binding(alias.name)
        if alias.asname is None and alias.name.split('.')[0] == name:
            return _Binding(name)
    return None


def _import_binding(
    statement: ast.stmt, name: str, context: str
) -> _Binding | None:
    """Return the binding an import statement makes for ``name``, if any."""
    if isinstance(statement, ast.Import):
        return _plain_import_binding(statement, name)
    if isinstance(statement, ast.ImportFrom):
        for alias in statement.names:
            if (alias.asname or alias.name) == name:
                source = _absolute_from(context, statement)
                return _Binding(source, alias.name)
    return None


def _binds_in_inner_scope(parent: ast.AST, child: ast.AST) -> bool:
    """Return whether ``child`` binds in a scope that ``parent`` opens.

    A comprehension variable belongs to the comprehension and a lambda body to
    the lambda. An assignment expression elsewhere in a comprehension, or in a
    lambda's default value, still binds the enclosing name.
    """
    if isinstance(parent, ast.comprehension):
        return child is parent.target
    if isinstance(parent, ast.Lambda):
        return child is parent.body
    return False


def _scope_nodes(node: ast.AST) -> Iterator[ast.AST]:
    """Yield ``node`` and the descendants that bind in its own scope."""
    pending = [node]
    while pending:
        current = pending.pop()
        yield current
        pending.extend(
            child
            for child in ast.iter_child_nodes(current)
            if not _binds_in_inner_scope(current, child)
        )


def _defines(statement: ast.stmt, name: str) -> bool:
    """Return whether a module-level statement defines ``name`` itself."""
    if isinstance(statement, _SCOPES):
        return statement.name == name
    if isinstance(statement, _BRANCHES):
        return False
    if isinstance(statement, ast.AnnAssign) and statement.value is None:
        return False
    targets: list[ast.AST] = [statement]
    if isinstance(statement, (ast.For, ast.AsyncFor)):
        targets = [statement.target]
    elif isinstance(statement, (ast.With, ast.AsyncWith)):
        targets = [
            item.optional_vars
            for item in statement.items
            if item.optional_vars is not None
        ]
    return any(
        isinstance(node, ast.Name)
        and isinstance(node.ctx, ast.Store)
        and node.id == name
        for target in targets
        for node in _scope_nodes(target)
    )


def _last_binding(
    tree: ast.Module, name: str, context: str
) -> _Binding | None:
    """Return the last module-level binding of ``name``, as Python runs it."""
    found: _Binding | None = None
    for statement in _module_level(tree.body):
        binding = _import_binding(statement, name, context)
        if binding is not None:
            found = binding
        elif _defines(statement, name):
            found = _DEFINED_HERE
    return found


def _next_hop(
    tree: _SourceTree, module: str, name: str
) -> tuple[str, str | None] | None:
    """Return where ``module`` imports ``name`` from, or ``None`` if owned.

    A package owns every name it exports, because its initializer is checked
    by this same rule; a plain module owns the names it defines itself.

    Raises:
        _UnresolvedImportError: The module or its binding cannot be found.
    """
    path = tree.locate(module)
    if path is None:
        raise _UnresolvedImportError(f'{module} cannot be located')
    if path.is_dir() or path.name == '__init__.py':
        return None
    binding = _last_binding(tree.parse(path), name, module.rpartition('.')[0])
    if binding is None:
        raise _UnresolvedImportError(f'{module} does not define {name}')
    if binding.module is None:
        return None
    return binding.module, binding.attribute


def _foreign_origin(
    tree: _SourceTree, package: str, module: str, name: str
) -> str | None:
    """Return the module outside ``package`` that ``name`` comes from.

    Returns ``None`` when the name is defined inside ``package``.

    Raises:
        _UnresolvedImportError: The name cannot be traced statically.
    """
    current: tuple[str, str | None] | None = (module, name)
    seen: set[tuple[str, str]] = set()
    while current is not None:
        source, attribute = current
        if not _is_inside(source, package):
            return source
        if attribute is None:
            return None
        if (source, attribute) in seen:
            raise _UnresolvedImportError(
                f'{attribute} is imported in a cycle through {source}'
            )
        seen.add((source, attribute))
        current = _next_hop(tree, source, attribute)
    return None


def _outside_message(package: str, source: str) -> str:
    """Describe an import of a module outside the initializer's package."""
    return f'{package} imports {source}, which is outside its package'


def _name_problem(
    tree: _SourceTree, package: str, source: str, name: str
) -> str | None:
    """Describe why one name imported from inside the package is foreign."""
    if name == '*':
        return f'{package} star-imports {source}; list each exported name'
    try:
        origin = _foreign_origin(tree, package, source, name)
    except _UnresolvedImportError as error:
        return f'{package} exports {name} from {source}, but {error}'
    if origin is None:
        return None
    return f'{package} re-exports {name} from {origin} through {source}'


def _from_import_problems(
    tree: _SourceTree, package: str, node: ast.ImportFrom
) -> Iterator[str]:
    """Yield the problems of one ``from`` import in an initializer."""
    try:
        source = _absolute_from(package, node)
    except _UnresolvedImportError as error:
        yield f'in {package}, {error}'
        return
    if source in EXEMPT_MODULES:
        return
    if not _is_inside(source, package):
        yield _outside_message(package, source)
        return
    for alias in node.names:
        problem = _name_problem(tree, package, source, alias.name)
        if problem is not None:
            yield problem


def _initializer_violations(
    tree: _SourceTree, path: Path, package: str
) -> Iterator[Violation]:
    """Yield every import in one initializer that leaves its package."""
    for node in ast.walk(tree.parse(path)):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if not _is_inside(alias.name, package):
                    message = _outside_message(package, alias.name)
                    yield Violation(path, node.lineno, message)
        elif isinstance(node, ast.ImportFrom):
            for message in _from_import_problems(tree, package, node):
                yield Violation(path, node.lineno, message)


def package_initializers(
    source_root: Path, package: str
) -> list[tuple[Path, str]]:
    """Return every importable ``__init__.py`` below ``package``, named."""
    initializers: list[tuple[Path, str]] = []
    for path in sorted((source_root / package).rglob('__init__.py')):
        parts = path.parent.relative_to(source_root).parts
        if all(part.isidentifier() for part in parts):
            initializers.append((path, '.'.join(parts)))
    return initializers


def find_violations(source_root: Path, package: str) -> list[Violation]:
    """Return the foreign imports of every initializer below ``package``."""
    tree = _SourceTree(source_root)
    return [
        violation
        for path, name in package_initializers(source_root, package)
        for violation in _initializer_violations(tree, path, name)
    ]


def main() -> int:
    """Check that package initializers export only their own modules."""
    initializers = package_initializers(SOURCE_ROOT, PACKAGE)
    if not initializers:
        sys.stderr.write(
            f'No package initializer found below {SOURCE_ROOT / PACKAGE}\n'
        )
        return 1

    violations = find_violations(SOURCE_ROOT, PACKAGE)
    if not violations:
        sys.stdout.write(
            f'  ok {len(initializers)} package initializers export only '
            'their own modules\n'
        )
        return 0

    sys.stderr.write(
        'Package initializer(s) export names owned by another package:\n'
    )
    for violation in violations:
        location = violation.path.relative_to(SOURCE_ROOT.parent)
        sys.stderr.write(
            f'  {location.as_posix()}:{violation.line}: {violation.message}\n'
        )
    sys.stderr.write(
        '\nAn __init__.py exports only names defined inside its own package. '
        'Export a name from the initializer of a package that contains the '
        'module defining it, or import it from that module directly.\n'
    )
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
