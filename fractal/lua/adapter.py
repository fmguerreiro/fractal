"""Discover statically resolvable Lua require calls."""

from __future__ import annotations

import posixpath
import re
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from fractal.language import Discovery, FileRole, Language, ScanContext, is_owner
from fractal.treesitter import sources, walk

if TYPE_CHECKING:
    from tree_sitter import Node
    from fractal.language import Rewrite


_MODULE = re.compile(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*\Z")


def classify(path: PurePosixPath) -> FileRole:
    owned = (is_owner(path) and not {"spec", "specs"}.intersection(path.parts[:-1])
             and not path.name.endswith(("_test.lua", "_spec.lua")))
    return FileRole(owns=owned, eligible=owned)


def _text(node: Node, source: bytes) -> bytes:
    return source[node.start_byte:node.end_byte]


def _require_call(node: Node, source: bytes) -> bool:
    if node.type != "function_call":
        return False
    name = node.child_by_field_name("name")
    return name is not None and name.type == "identifier" and _text(name, source) == b"require"


def _unsupported_require(node: Node, source: bytes) -> bool:
    if node.type == "bracket_index_expression":
        table = node.child_by_field_name("table")
        if table is not None and _text(table, source) in (b"_G", b"_ENV"):
            return True
    if node.type != "identifier" or _text(node, source) != b"require":
        return False
    parent = node.parent
    if parent is None:
        return True
    if parent.type == "function_call" and parent.child_by_field_name("name") == node:
        return False
    if parent.type == "dot_index_expression":
        table = parent.child_by_field_name("table")
        return table is not None and _text(table, source) in (b"_G", b"_ENV")
    return True


def _module(call: Node, source: bytes) -> str:
    arguments = call.child_by_field_name("arguments")
    values = [] if arguments is None else [n for n in arguments.named_children if n.type != "comment"]
    if len(values) != 1 or values[0].type != "string":
        raise ValueError("dynamic or unsupported require call")
    value = values[0]
    raw = _text(value, source)
    if (raw[:1] not in (b"'", b'"') or raw[-1:] != raw[:1] or b"\\" in raw
            or any(n.type != "string_content" for n in value.named_children)):
        raise ValueError("dynamic or unsupported require path")
    try:
        name = raw[1:-1].decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError("unsupported require path") from error
    if not _MODULE.fullmatch(name):
        raise ValueError("unsupported require path")
    return name


def _binding_scope(node: Node, tree: Node) -> tuple[int, int]:
    parent = node.parent
    assert parent is not None
    if parent.type == "assignment_statement":
        parent = parent.parent
        assert parent is not None
    if parent.type in {"variable_declaration", "for_generic_clause"}:
        node = parent
        parent = node.parent
        assert parent is not None
    if node.type in {"parameters", "for_generic_clause", "for_numeric_clause"}:
        return node.end_byte, parent.end_byte
    if node.type == "variable_declaration" or (node.type == "function_declaration"
                                                and node.children[0].type == "local"):
        start = node.start_byte if node.type == "function_declaration" else node.end_byte
        if parent.parent is not None and parent.parent.type == "repeat_statement":
            parent = parent.parent
        return start, parent.end_byte
    # A global reassignment can affect closures defined before the write.
    return 0, tree.end_byte


def discover(context: ScanContext) -> Discovery:
    root = context.directory.relative_to(context.root).as_posix()
    roots = dict.fromkeys(context.files, root)
    edges: list[dict[str, str | bool]] = []
    diagnostics: list[dict[str, str | int]] = []
    fixed: set[str] = set()
    for file, source, tree in sources(context, "lua", diagnostics, fixed=fixed):
        calls: list[Node] = []
        scopes: list[tuple[int, int]] = []
        for node in walk(tree):
            if _require_call(node, source):
                calls.append(node)
            elif node.type in {"variable_list", "parameters", "function_declaration", "for_numeric_clause"}:
                for name in node.children_by_field_name("name"):
                    target = _text(name, source)
                    if target == b"require" and not any(a <= node.start_byte < b for a, b in scopes):
                        scopes.append(_binding_scope(node, tree))
                    elif re.fullmatch(rb"_(?:G|ENV)\s*\.\s*require", target):
                        scopes = [(0, tree.end_byte)]
        for call in calls:
            try:
                if any(start <= call.start_byte < end for start, end in scopes):
                    raise ValueError("require may be shadowed or reassigned")
                name = _module(call, source)
                path = PurePosixPath(root, *name.split("."))
                candidates = [target for target in (f"{path}.lua", str(path / "init.lua")) if target in roots]
                if len(candidates) != 1:
                    fixed.update(candidates)
                    raise ValueError(f"{'ambiguous' if candidates else 'unresolved'} local require: {name}")
                edges.append({"from": file, "to": candidates[0], "rewriteable": True})
            except ValueError as error:
                diagnostics.append({"file": file, "line": call.start_point.row + 1, "reason": str(error)})
    edges.sort(key=lambda edge: (edge["from"], edge["to"]))
    diagnostics.sort(key=lambda item: (str(item["file"]), int(item.get("line", 0)), str(item["reason"])))
    return Discovery(roots, edges, diagnostics, fixed=fixed)


def rewrite(plan: Rewrite) -> None:
    context = plan.context
    root = context.directory.relative_to(context.root).as_posix()
    original = set(context.files)
    destination = {plan.destination(file) for file in original}
    diagnostics: list[dict[str, Any]] = []
    for file, source, tree in sources(context, "lua", diagnostics):
        for call in walk(tree):
            if _unsupported_require(call, source):
                raise ValueError(f"unsupported use of require in {file}")
            if not _require_call(call, source):
                continue
            name = _module(call, source)
            path = PurePosixPath(root, *name.split("."))
            candidates = [target for target in (f"{path}.lua", str(path / "init.lua"))
                          if target in original]
            if len(candidates) != 1:
                raise ValueError(f"ambiguous or unresolved local require: {name}")
            target = plan.destination(candidates[0])
            unchanged = [candidate for candidate in (f"{path}.lua", str(path / "init.lua"))
                         if candidate in destination]
            if target == candidates[0] and unchanged == [target]:
                continue
            relative = posixpath.relpath(target, root)
            if relative.startswith("../") or not relative.endswith(".lua"):
                raise ValueError(f"Lua module moved outside its search root: {target}")
            modules = [relative[:-len(".lua")]]
            if relative.endswith("/init.lua"):
                modules.insert(0, relative[:-len("/init.lua")])
            new_name = ""
            for module in modules:
                candidate_name = module.replace("/", ".")
                if not _MODULE.fullmatch(candidate_name):
                    continue
                new_path = PurePosixPath(root, *candidate_name.split("."))
                resolved = [candidate for candidate in (f"{new_path}.lua", str(new_path / "init.lua"))
                            if candidate in destination]
                if resolved == [target]:
                    new_name = candidate_name
                    break
            if not new_name:
                raise ValueError(f"ambiguous or unsupported Lua module after move: {target}")
            if name != new_name:
                arguments = call.child_by_field_name("arguments")
                assert arguments is not None
                literal = next(child for child in arguments.named_children if child.type == "string")
                plan.replace(file, literal.start_byte + 1, literal.end_byte - 1, new_name)
    if diagnostics:
        raise ValueError(f"cannot rewrite malformed Lua sources: {diagnostics[0]}")


LANGUAGE = Language(name="lua", extensions=(".lua",), discover=discover, classify=classify,
                    rewrite=rewrite)
