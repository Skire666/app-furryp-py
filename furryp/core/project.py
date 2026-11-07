"""Modules of a project: names of files, imports and patterns (SPEC FUR402).

The name of a file is its path relative to the deepest source root that holds
it, in dotted notation: ``pkg/__init__.py`` is ``pkg``. With the roots ``.`` and
``src``, ``src/app/m.py`` is ``app.m``, whatever their order. Relative imports
start from the package of the module, and one that goes above the top level
names nothing.

Whether a pattern names a module of the project is read on the disk, not from
the files being checked, so that checking a single file gives the same answer.
The names are compared exactly, as Python imports them, even on a file system
that ignores case.

A pattern ``a.b`` matches ``a.b`` and the modules below it, but not ``a.bc``; ``*`` stands for exactly one segment.

As in ruff 0.17.3 (TID251), ``from X import y`` names the module ``X``, at the
position of the statement, and the member ``X.y``, at the position of ``y``. A
pattern that matches ``X`` is not tested again on its members, so that ``from
app.infra import x, y`` breaks a contract once.
"""

import ast
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path, PurePath

from furryp.core.ast_utils import BLOCK_NODES, DOT, IMPORT_TYPES
from furryp.core.names import STAR, ImportTable, is_type_checking_test

PACKAGE_MODULE = "__init__"
WILDCARD = "*"
MODULE_SUFFIX = ".py"

type ImportNode = ast.Import | ast.ImportFrom


@dataclass(frozen=True, slots=True)
class ModuleName:
    """Dotted name of a file, and the package its relative imports start from."""

    name: str
    package: str


def module_name(relative: PurePath) -> ModuleName | None:
    """Return the module of a path relative to its source root.

    A root itself and its own ``__init__.py`` have no name.
    """
    if not relative.parts:
        return None
    parts = relative.with_suffix("").parts
    if parts[-1:] == (PACKAGE_MODULE,):
        parts = parts[:-1]
        package = DOT.join(parts)
    else:
        package = DOT.join(parts[:-1])
    return ModuleName(DOT.join(parts), package) if parts else None


def _is_named(entry: Path, segment: str, last: bool) -> bool:
    """Whether ``entry`` is a package named ``segment`` (``*``: any name), or a module if ``last``."""
    if entry.is_dir():
        name = entry.name
    elif last and entry.suffix == MODULE_SUFFIX:
        name = entry.stem
    else:
        return False
    return segment in {WILDCARD, name}


def _entries_named(directory: Path, segment: str, last: bool) -> list[Path]:
    """Return what ``segment`` names in ``directory``; nothing if it cannot be listed."""
    try:
        entries = list(directory.iterdir())
    except OSError:
        return []
    return [entry for entry in entries if _is_named(entry, segment, last)]


@dataclass(frozen=True, slots=True)
class ProjectContext:
    """The root of the project and its source roots."""

    root: Path
    source_roots: tuple[Path, ...] = ()

    def module_of(self, path: Path) -> ModuleName | None:
        """Return the module of the file at ``path``, ``None`` if it is outside of the source roots.

        The deepest source root that holds the file gives its name.
        """
        holders = [source_root for source_root in self.source_roots if path.is_relative_to(source_root)]
        if not holders:
            return None
        deepest = max(holders, key=lambda source_root: len(source_root.parts))
        return module_name(path.relative_to(deepest))

    def has_module(self, pattern: str) -> bool:
        """Whether a package or a module on the disk has a name that ``pattern`` matches exactly.

        A candidate found under a source root keeps its place only if a deeper root does not rename it.
        """
        segments = pattern.split(DOT)
        found = list(self.source_roots)
        for index, segment in enumerate(segments):
            last = index == len(segments) - 1
            found = [entry for directory in found for entry in _entries_named(directory, segment, last)]
        return any(self._depth_of(entry) == len(segments) for entry in found)

    def _depth_of(self, path: Path) -> int:
        """Return the number of segments in the name of ``path``, 0 if it has none."""
        module = self.module_of(path)
        return 0 if module is None else len(module.name.split(DOT))


def absolute_module(package: str, level: int, module: str | None) -> str | None:
    """Return the module named by ``from {dots}{module} import``, seen from ``package``.

    Return ``None`` if it goes above the top level.
    """
    if level == 0:
        return module
    segments = package.split(DOT) if package else []
    if level > len(segments):
        return None
    kept = segments[: len(segments) - level + 1]
    return DOT.join([*kept, module] if module else kept)


def module_matches(pattern: str, module: str) -> bool:
    """Whether ``module`` is ``pattern`` or below it (segment boundary)."""
    expected = pattern.split(DOT)
    segments = module.split(DOT)
    return len(segments) >= len(expected) and all(
        wanted in {WILDCARD, segment} for wanted, segment in zip(expected, segments, strict=False)
    )


def matched_prefix(pattern: str, module: str) -> str:
    """Return the part of ``module`` that ``pattern`` matches, without jokers."""
    return DOT.join(module.split(DOT)[: pattern.count(DOT) + 1])


@dataclass(frozen=True, slots=True)
class ImportTarget:
    """A module named by an import; ``parent`` is ``X`` for a member ``X.y``."""

    name: str
    node: ImportNode | ast.alias
    parent: str | None = None

    def matched_by(self, pattern: str) -> bool:
        """Whether ``pattern`` matches this target and not already its parent."""
        if not module_matches(pattern, self.name):
            return False
        return self.parent is None or not module_matches(pattern, self.parent)


def import_targets(node: ImportNode, package: str) -> Iterator[ImportTarget]:
    """Yield the modules named by an import, seen from ``package``."""
    if isinstance(node, ast.Import):
        for alias in node.names:
            yield ImportTarget(alias.name, alias)
        return
    module = absolute_module(package, node.level, node.module)
    if module is None:
        return
    yield ImportTarget(module, node)
    for alias in node.names:
        if alias.name != STAR:
            yield ImportTarget(module + DOT + alias.name, alias, module)


def _blocks(node: ast.AST, guarded: bool, imports: ImportTable) -> list[tuple[ast.AST, bool]]:
    """Return the statements directly in ``node``, each with whether it runs only for a type checker.

    An ``else`` is executed code, as for ruff.
    """
    if isinstance(node, ast.If) and is_type_checking_test(node.test, imports):
        return [*((child, True) for child in node.body), *((child, guarded) for child in node.orelse)]
    return [(child, guarded) for child in ast.iter_child_nodes(node) if isinstance(child, BLOCK_NODES)]


def all_imports(tree: ast.Module, imports: ImportTable) -> Iterator[tuple[ImportNode, bool]]:
    """Yield the imports of ``tree`` at any depth, in the order of the source.

    Each one comes with whether it is in the body of a ``TYPE_CHECKING`` block.

    The walk uses a stack: an ``elif`` chain can be deeper than the recursion limit.
    """
    stack: list[tuple[ast.AST, bool]] = [(tree, False)]
    while stack:
        node, guarded = stack.pop()
        if isinstance(node, IMPORT_TYPES):
            yield node, guarded
        else:
            stack.extend(reversed(_blocks(node, guarded, imports)))
