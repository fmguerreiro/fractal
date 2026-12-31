"""Resolve imports to whole packages, retaining the source of each reference."""

from __future__ import annotations

from collections import ChainMap, defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Callable

from fractal.language import Discovery, FileRole, ScanContext
from fractal.treesitter import sources

if TYPE_CHECKING:
    from tree_sitter import Node


@dataclass
class Reference:
    name: str
    line: int
    kind: str = "symbol"
    scope: str = ""


@dataclass
class PackageSource:
    name: str
    references: list[Reference]
    symbols: set[str]
    fixed: bool = False


def inventory(context: ScanContext) -> Discovery:
    root = context.directory.relative_to(context.root).as_posix()
    members: dict[str, list[str]] = defaultdict(list)
    for file in context.files:
        members[str(PurePosixPath(file).parent)].append(file)
    for files in members.values():
        files.sort()
    return Discovery(dict.fromkeys(members, root), [], [], fixed={root}, members=members)


def _resolve(reference: Reference, packages: Mapping[str, set[str]],
             symbols: Mapping[str, set[str]], scope: str = "") -> set[str] | None:
    if reference.kind != "symbol" and reference.name in packages:
        return packages[reference.name]
    if reference.kind != "package":
        name = reference.name
        while name:
            if name in symbols:
                return symbols[name]
            name = name.rpartition(".")[0]
            if name in packages and name != scope and not scope.startswith(name + "."):
                return set()
    return None


def discover(language: str, parse: Callable[[str, Node], PackageSource],
             classify: Callable[[PurePosixPath], FileRole], context: ScanContext) -> Discovery:
    result = inventory(context)
    declarations: dict[str, PackageSource] = {}
    for file, _, node in sources(context, language, result.diagnostics):
        try:
            declarations[file] = parse(file, node)
        except ValueError as error:
            result.diagnostics.append({"file": file, "line": 1, "reason": str(error)})

    packages: dict[str, set[str]] = {}
    symbols: dict[str, set[str]] = {}
    test_packages: dict[str, set[str]] = {}
    test_symbols: dict[str, set[str]] = {}
    observers = {file for file in declarations if not classify(PurePosixPath(file)).owns}
    for directory, files in result.members.items():
        names = set[str]()
        for file in files:
            source = declarations.get(file)
            if source is None or not source.name or source.fixed:
                result.fixed.add(directory)
            if source is None or not source.name:
                continue
            if file in observers:
                package_index, symbol_index = test_packages, test_symbols
            else:
                names.add(source.name)
                package_index, symbol_index = packages, symbols
            package_index.setdefault(source.name, set()).add(directory)
            for symbol in source.symbols:
                symbol_index.setdefault(f"{source.name}.{symbol}", set()).add(directory)
        if len(names) > 1:
            result.fixed.add(directory)
            result.diagnostics.append({"file": files[0], "line": 1, "reason": "multiple packages in directory"})

    for name, directories in packages.items():
        if len(directories) > 1:
            result.fixed.update(directories)
            result.diagnostics.append({"file": result.members[min(directories)][0], "line": 1,
                                       "reason": f"package spans directories: {name}"})
    production = packages, symbols
    including_tests = ChainMap(packages, test_packages), ChainMap(symbols, test_symbols)
    for file, source in declarations.items():
        directory = str(PurePosixPath(file).parent)
        visible = including_tests if file in observers else production
        for reference in source.references:
            scope = reference.scope
            targets = None
            while scope:
                candidate = Reference(f"{scope}.{reference.name}", reference.line, reference.kind)
                targets = _resolve(candidate, *visible, scope)
                if targets is not None:
                    break
                scope = scope.rpartition(".")[0]
            else:
                targets = _resolve(reference, *visible)
            if targets is None:
                continue
            if len(targets) != 1:
                result.diagnostics.append({"file": file, "line": reference.line,
                                           "reason": f"ambiguous or unresolved import: {reference.name}"})
            elif directory not in targets:
                result.edges.append({"from": directory, "to": next(iter(targets)), "source": file,
                                     "rewriteable": True})
    return result
