"""Rewrite literal Ruby requires and conventional Rails constant names."""

from __future__ import annotations

import posixpath
from typing import TYPE_CHECKING

from fractal.treesitter import sources, walk
from ._shared import (_autoload_name, _constant_references, _is_require, _rails_root,
                      _relative_path, _resolve_constant, _unsupported_require)

if TYPE_CHECKING:
    from tree_sitter import Node
    from fractal.language import Rewrite


def _declarations(node: Node, source: bytes, nesting: tuple[str, ...] = ()):
    if node.type in ("class", "module"):
        name = node.child_by_field_name("name")
        if name is not None:
            text = source[name.start_byte:name.end_byte].decode("utf-8")
            qualified = text.removeprefix("::")
            if not text.startswith("::") and nesting:
                qualified = f"{nesting[0]}::{qualified}"
            yield name, text, nesting, qualified
            for child in node.named_children:
                if child != name:
                    child_nesting = (qualified, *nesting) if child.type == "body_statement" else nesting
                    yield from _declarations(child, source, child_nesting)
            return
    for child in node.named_children:
        yield from _declarations(child, source, nesting)


def _replacement(name: str, nesting: tuple[str, ...], index: dict[str, list[str]],
                 renamed: dict[str, str]) -> str | None:
    resolved = _resolve_constant(name, nesting, index)
    if resolved is None:
        return None
    candidate, length = resolved
    if len(index[candidate]) != 1:
        raise ValueError(f"ambiguous Rails constant: {name}")
    if candidate not in renamed:
        return None
    parts = name.removeprefix("::").split("::")
    return "::" + "::".join([renamed[candidate], *parts[length:]])


def rewrite(plan: Rewrite) -> None:
    context = plan.context
    diagnostics = []
    files = list(sources(context, "ruby", diagnostics))
    if diagnostics:
        raise ValueError("cannot rewrite malformed Ruby")
    markers: dict[str, bool] = {}
    roots = {file: _rails_root(context, file, markers) for file in context.files}
    indexes: dict[str, dict[str, list[str]]] = {}
    for file, root in roots.items():
        name = _autoload_name(root, file) if root is not None else None
        if root is not None and name is not None:
            indexes.setdefault(root, {}).setdefault(name, []).append(file)

    renamed: dict[str, dict[str, str]] = {}
    for old, new in plan.moves.items():
        root = roots[old]
        old_name = _autoload_name(root, old) if root is not None else None
        new_name = _autoload_name(root, new) if root is not None else None
        if root is not None and (old_name is not None or new_name is not None):
            if old_name is None or new_name is None:
                raise ValueError(f"unsupported Rails autoload move: {old} -> {new}")
            if len(indexes[root][old_name]) != 1 or (new_name in indexes[root] and new_name != old_name):
                raise ValueError(f"ambiguous Rails autoload move: {old} -> {new}")
            if old_name != new_name:
                renamed.setdefault(root, {})[old_name] = new_name

    for root, names in renamed.items():
        if len(set(names.values())) != len(names):
            raise ValueError("Rails autoload names collide")
        for old_name, new_name in names.items():
            if new_name.startswith(old_name + "::") or old_name.startswith(new_name + "::"):
                raise ValueError("moving a Rails constant into its own namespace is unsupported")
            if any(other.startswith(old_name + "::") for other in indexes[root]):
                raise ValueError(f"moving a Rails namespace with autoloaded descendants is unsupported: {old_name}")

    declarations: dict[tuple[str, str], int] = {}
    declared: dict[str, set[str]] = {}
    for file, source, tree in files:
        root = roots[file]
        if root is not None and root in renamed:
            declared.setdefault(root, set()).update(
                qualified for _, _, _, qualified in _declarations(tree, source)
            )
    for file, source, tree in files:
        for node in walk(tree):
            if _unsupported_require(node, source):
                raise ValueError(f"unsupported indirect relative require in {file}")
            if node.type != "call" or not _is_require(node, source):
                continue
            name = _relative_path(node, source)
            target = posixpath.normpath(posixpath.join(posixpath.dirname(file), name))
            if target not in context.files:
                raise ValueError(f"unresolved local require: {name}")
            if file not in plan.moves and target not in plan.moves:
                continue
            destination = plan.destination(target)
            relative = posixpath.relpath(destination, posixpath.dirname(plan.destination(file)) or ".")
            arguments = node.child_by_field_name("arguments")
            assert arguments is not None
            argument = arguments.named_children
            value = next(child for child in argument if child.type != "comment")
            raw = source[value.start_byte:value.end_byte]
            if not raw[1:-1].endswith(b".rb"):
                relative = relative[:-3]
            plan.replace(file, value.start_byte + 1, value.end_byte - 1, relative)

        root = roots[file]
        if root is None or root not in renamed:
            continue
        index, names = indexes[root], renamed[root]
        for node in walk(tree):
            raw = source[node.start_byte:node.end_byte]
            if node.type == "call":
                method = node.child_by_field_name("method")
                method_name = source[method.start_byte:method.end_byte] if method is not None else b""
                if method_name in {b"const_get", b"const_set", b"autoload", b"constantize", b"safe_constantize", b"eval", b"class_eval", b"module_eval", b"inflect", b"push_dir", b"collapse", b"ignore"}:
                    raise ValueError(f"unsupported dynamic Rails constant or loader configuration in {file}")
            if node.type in {"identifier", "constant"} and raw in {b"autoload_paths", b"autoload_once_paths", b"eager_load_paths", b"autoloaders", b"inflections"}:
                raise ValueError(f"unsupported Rails loader configuration in {file}")
            if node.type in {"assignment", "operator_assignment"}:
                left = node.child_by_field_name("left")
                if left is not None and left.type in {"constant", "scope_resolution"}:
                    text = source[left.start_byte:left.end_byte].decode("utf-8")
                    if any(text.removeprefix("::").split("::")[-1] == name.split("::")[-1] for name in names):
                        raise ValueError(f"unsupported Rails constant assignment in {file}")

        for node, text, nesting, qualified in _declarations(tree, source):
            if qualified in names:
                declarations[root, qualified] = declarations.get((root, qualified), 0) + (file == index[qualified][0])
                plan.replace(file, node.start_byte, node.end_byte, "::" + names[qualified])
            elif "::" in text:
                replacement = _replacement(text, nesting, index, names)
                if replacement is not None:
                    plan.replace(file, node.start_byte, node.end_byte, replacement)
        for node, text, nesting in _constant_references(tree, source):
            replacement = _replacement(text, nesting, index, names)
            if replacement is not None:
                first = text.removeprefix("::").split("::")[0]
                if not text.startswith("::") and any(
                    f"{scope}::{first}" in declared[root] and f"{scope}::{first}" not in index
                    for scope in nesting
                ):
                    raise ValueError(f"ambiguous local Rails constant: {text} in {file}")
                plan.replace(file, node.start_byte, node.end_byte, replacement)

    for root, names in renamed.items():
        for name in names:
            if declarations.get((root, name), 0) != 1:
                raise ValueError(f"Rails autoload file must declare {name} exactly once")
