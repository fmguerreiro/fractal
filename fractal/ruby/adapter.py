"""Discover literal Ruby require_relative dependencies without executing code."""

from __future__ import annotations

import posixpath
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from fractal.language import Discovery, FileRole, Language, ScanContext, is_owner
from fractal.treesitter import parser, walk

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


def discover(context: ScanContext) -> Discovery:
    ruby = parser("ruby")
    roots = dict.fromkeys(context.files, context.directory.relative_to(context.root).as_posix())
    edges: list[dict[str, Any]] = []
    diagnostics: list[dict[str, Any]] = []
    for file in context.files:
        source = (context.root / file).read_bytes()
        tree = ruby.parse(source)
        for node in walk(tree.root_node):
            if node.is_error or node.is_missing:
                reason = "malformed Ruby syntax"
            elif node.type == "call" and not node.has_error and _is_require(node, source):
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
            else:
                continue
            diagnostics.append({"file": file, "line": node.start_point.row + 1, "reason": reason})
    return Discovery(roots, edges, diagnostics)


LANGUAGE = Language(name="ruby", extensions=(".rb",), discover=discover, classify=classify)
