"""Discover Ruby relative requires and conventional Rails autoload references."""

from __future__ import annotations

import posixpath
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from fractal.language import Discovery, FileRole, Language, ScanContext, is_owner
from fractal.treesitter import sources, walk
from ._shared import (_autoload_name, _constant_references, _is_require, _rails_root,
                      _relative_path, _resolve_constant, _unsupported_require)
from .rewrite import rewrite

if TYPE_CHECKING:
    from tree_sitter import Node


def classify(path: PurePosixPath) -> FileRole:
    owned = (is_owner(path) and not {"spec", "specs"}.intersection(path.parts[:-1])
             and not path.name.endswith(("_test.rb", "_spec.rb")))
    return FileRole(owns=owned, eligible=owned)


def _autoload_edges(file: str, tree: Node, source: bytes, index: dict[str, list[str]],
                    edges: list[dict[str, Any]], diagnostics: list[dict[str, Any]], fixed: set[str]) -> None:
    for node, name, nesting in _constant_references(tree, source):
        resolved = _resolve_constant(name, nesting, index)
        if resolved is None:
            continue
        targets = index[resolved[0]]
        if len(targets) > 1:
            diagnostics.append({"file": file, "line": node.start_point.row + 1,
                                "reason": f"ambiguous Rails autoload constant: {name}"})
            fixed.update(targets)
        elif targets[0] != file:
            edges.append({"from": file, "to": targets[0], "rewriteable": True})


def discover(context: ScanContext) -> Discovery:
    roots = dict.fromkeys(context.files, context.directory.relative_to(context.root).as_posix())
    edges: list[dict[str, Any]] = []
    diagnostics: list[dict[str, Any]] = []
    fixed: set[str] = set()
    markers: dict[str, bool] = {}
    rails_roots = {file: _rails_root(context, file, markers) for file in context.files}
    indexes: dict[str, dict[str, list[str]]] = {}
    for file in sorted(context.files):
        root = rails_roots[file]
        name = _autoload_name(root, file) if root is not None else None
        if root is not None and name is not None:
            indexes.setdefault(root, {}).setdefault(name, []).append(file)
    for file, source, tree in sources(context, "ruby", diagnostics, fixed=fixed):
        root = rails_roots[file]
        if root is not None:
            _autoload_edges(file, tree, source, indexes.get(root, {}), edges, diagnostics, fixed)
        for node in walk(tree):
            if _unsupported_require(node, source):
                diagnostics.append({"file": file, "line": node.start_point.row + 1,
                                    "reason": "unsupported indirect relative require"})
                continue
            if node.type != "call" or not _is_require(node, source):
                continue
            try:
                name = _relative_path(node, source)
            except ValueError as error:
                reason = str(error)
            else:
                target = posixpath.normpath(posixpath.join(posixpath.dirname(file), name))
                if target in roots:
                    edges.append({"from": file, "to": target, "rewriteable": True})
                    continue
                reason = f"unresolved local require: {name}"
            diagnostics.append({"file": file, "line": node.start_point.row + 1, "reason": reason})
    return Discovery(roots, edges, diagnostics, fixed=fixed)


LANGUAGE = Language(name="ruby", extensions=(".rb",), discover=discover, classify=classify, rewrite=rewrite)
