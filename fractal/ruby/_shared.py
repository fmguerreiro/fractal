"""Shared Ruby parsing and Rails name resolution helpers."""

from __future__ import annotations

import posixpath
from collections.abc import Iterator
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from fractal.language import ScanContext
from fractal.treesitter import parser, walk

if TYPE_CHECKING:
    from tree_sitter import Node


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
    if receiver is None:
        return True
    while receiver.type == "parenthesized_statements":
        values = [child for child in receiver.named_children if not child.is_extra]
        if not values:
            return False
        receiver = values[-1]
    if receiver.type == "scope_resolution" and receiver.child_by_field_name("scope") is None:
        receiver = receiver.child_by_field_name("name")
    return receiver is not None and receiver.type == "constant" and receiver.text == b"Kernel"


def _unsupported_require(node: Node, source: bytes) -> bool:
    raw = source[node.start_byte:node.end_byte]
    if node.type in {"simple_symbol", "symbol"} and raw in {b":require_relative", b":'require_relative'", b':"require_relative"'}:
        return True
    if node.type == "identifier" and raw == b"require_relative":
        parent = node.parent
        return parent is None or parent.type != "call" or parent.child_by_field_name("method") != node
    if node.type == "call":
        method = node.child_by_field_name("method")
        arguments = node.child_by_field_name("arguments")
        if (method is not None and source[method.start_byte:method.end_byte] in {b"send", b"__send__", b"public_send", b"method"}
                and arguments is not None):
            return any(source[child.start_byte:child.end_byte] in {b"'require_relative'", b'"require_relative"'}
                       for child in arguments.named_children)
    return False


def _resolve_constant(name: str, nesting: tuple[str, ...], index: dict[str, list[str]]
                      ) -> tuple[str, int] | None:
    parts = name.removeprefix("::").split("::")
    scopes = (*nesting, "") if not name.startswith("::") else ("",)
    for scope in scopes:
        first = f"{scope}::{parts[0]}" if scope else parts[0]
        if first not in index and not any(key.startswith(first + "::") for key in index):
            continue
        for length in range(len(parts), 0, -1):
            candidate = "::".join([first, *parts[1:length]])
            if candidate in index:
                return candidate, length
        return None
    return None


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


