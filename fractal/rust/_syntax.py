"""Helpers for reading Rust syntax trees."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fractal.treesitter import walk

if TYPE_CHECKING:
    from tree_sitter import Node


def _text(node: Node, source: bytes) -> str:
    return source[node.start_byte:node.end_byte].decode("utf-8")


def _path(node: Node, source: bytes) -> tuple[str, ...]:
    if source.startswith(b"::", node.start_byte):
        return ("",)
    return tuple(_text(part, source).removeprefix("r#") for part in walk(node)
                 if part.type in {"identifier", "crate", "self", "super"})


def _imports(node: Node, source: bytes, prefix: tuple[str, ...] = ()) -> list[tuple[str, ...]]:
    if node.type == "scoped_use_list":
        path = node.child_by_field_name("path")
        group = node.child_by_field_name("list")
        if path is None or group is None:
            raise ValueError("unsupported Rust use declaration")
        return _imports(group, source, prefix + _path(path, source))
    if node.type == "use_list":
        return [item for child in node.named_children if not child.is_extra
                for item in _imports(child, source, prefix)]
    if node.type == "use_as_clause":
        path = node.child_by_field_name("path")
        if path is None:
            raise ValueError("unsupported Rust use alias")
        return _imports(path, source, prefix)
    if node.type == "use_wildcard":
        if not node.named_children:
            return [prefix]
        return _imports(node.named_children[0], source, prefix)
    if node.type in {"identifier", "scoped_identifier", "crate", "self", "super"}:
        parts = _path(node, source)
        if parts == ("self",) and prefix:
            return [prefix]
        return [prefix + parts]
    raise ValueError("unsupported Rust use declaration")
