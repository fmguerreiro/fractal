"""Discover Ruby relative requires and conventional Rails autoload references."""

from __future__ import annotations

import posixpath
from collections.abc import Iterator
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from fractal.language import Discovery, FileRole, Language, ScanContext, is_owner
from fractal.treesitter import parser, sources, walk

if TYPE_CHECKING:
    from tree_sitter import Node


def classify(path: PurePosixPath) -> FileRole:
    owned = (is_owner(path) and not {"spec", "specs"}.intersection(path.parts[:-1])
             and not path.name.endswith(("_test.rb", "_spec.rb")))
    return FileRole(owns=owned, eligible=owned)


def _relative_path(call: Node, source: bytes) -> str:
    arguments = call.child_by_field_name("arguments")
    values = [] if arguments is None else [child for child in arguments.named_children if child.type != "comment"]
    if len(values) != 1 or call.child_by_field_name("block") is not None:
        raise ValueError("ambiguous or unsupported relative require call")
    value = values[0]
    raw = source[value.start_byte:value.end_byte]
    if (value.type != "string" or raw[:1] not in (b"'", b'"')
            or any(child.type != "string_content" for child in value.named_children)
            or b"\\" in raw):
        raise ValueError("dynamic or unsupported relative require path")
    name = raw[1:-1].decode("utf-8")
    if name.startswith("/") or "\0" in name or posixpath.basename(name) in ("", ".", ".."):
        raise ValueError("unsupported relative require path")
    return name if name.endswith(".rb") else name + ".rb"


def _is_require(call: Node, source: bytes) -> bool:
    method = call.child_by_field_name("method")
    if method is None or source[method.start_byte:method.end_byte] != b"require_relative":
        return False
    receiver = call.child_by_field_name("receiver")
    return receiver is None or source[receiver.start_byte:receiver.end_byte] == b"Kernel"


def _rails_root(context: ScanContext, file: str, markers: dict[str, bool]) -> str | None:
    """Find the closest Rails application without following symbolic paths."""
    parent = PurePosixPath(file).parent
    for directory in (parent, *parent.parents):
        marker = directory / "config" / "application.rb"
        key = marker.as_posix()
        if key not in markers:
            current = context.root
            safe = True
            for part in marker.parts:
                current = current / part
                if current.is_symlink():
                    safe = False
                    break
            markers[key] = False
            if safe and current.is_file():
                source = current.read_bytes()
                tree = parser("ruby").parse(source)
                markers[key] = any(
                    node.type == "superclass" and any(
                        source[child.start_byte:child.end_byte] in (b"Rails::Application", b"::Rails::Application")
                        for child in node.named_children)
                    for node in walk(tree.root_node)
                )
        if markers[key]:
            return directory.as_posix()
    return None


def _autoload_name(root: str, file: str) -> str | None:
    path = PurePosixPath(file)
    try:
        parts = path.relative_to(PurePosixPath(root) / "app").parts
    except ValueError:
        return None
    if len(parts) < 2 or parts[0] in {"assets", "javascript", "views"}:
        return None
    names = list(parts[1:-1]) + [Path(parts[-1]).stem]
    if names[0] == "concerns":
        names = names[1:]
    if not names or any(not part or not all(word and word.islower() and word.isalnum()
                                             for word in part.split("_")) for part in names):
        return None
    return "::".join("".join(word.capitalize() for word in part.split("_")) for part in names)


def _constant_references(node: Node, source: bytes, nesting: tuple[str, ...] = ()
                         ) -> Iterator[tuple[Node, str, tuple[str, ...]]]:
    if node.type in ("class", "module"):
        name = node.child_by_field_name("name")
        if name is not None:
            declared = source[name.start_byte:name.end_byte].decode("utf-8")
            qualified = declared.removeprefix("::")
            if not declared.startswith("::") and nesting:
                qualified = f"{nesting[0]}::{qualified}"
            for child in node.named_children:
                if child != name:
                    child_nesting = (qualified, *nesting) if child.type == "body_statement" else nesting
                    yield from _constant_references(child, source, child_nesting)
            return
    if node.type in ("constant", "scope_resolution"):
        parent = node.parent
        if parent is not None and (parent.type in {"left_assignment_list", "destructured_left_assignment",
                                                   "rest_assignment"} or
                                   (parent.type in {"assignment", "operator_assignment"}
                                    and parent.child_by_field_name("left") == node)):
            return
        text = source[node.start_byte:node.end_byte].decode("utf-8")
        if all(part and part[0].isupper() for part in text.removeprefix("::").split("::")):
            yield node, text, nesting
            return
    for child in node.named_children:
        yield from _constant_references(child, source, nesting)


def _autoload_edges(file: str, tree: Node, source: bytes, index: dict[str, list[str]],
                    edges: list[dict[str, Any]], diagnostics: list[dict[str, Any]], fixed: set[str]) -> None:
    for node, name, nesting in _constant_references(tree, source):
        parts = name.removeprefix("::").split("::")
        for length in range(1, len(parts) + 1):
            bare = "::".join(parts[:length])
            candidates = ([f"{scope}::{bare}" for scope in nesting] if not name.startswith("::") else [])
            candidates.append(bare)
            for candidate in candidates:
                targets = index.get(candidate, [])
                if not targets:
                    continue
                if len(targets) > 1:
                    diagnostics.append({"file": file, "line": node.start_point.row + 1,
                                        "reason": f"ambiguous Rails autoload constant: {name}"})
                    fixed.update(targets)
                elif targets[0] != file:
                    edges.append({"from": file, "to": targets[0], "rewriteable": True})
                break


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


LANGUAGE = Language(name="ruby", extensions=(".rb",), discover=discover, classify=classify)
