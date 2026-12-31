"""Rewrite Composer class names and literal includes when PHP files move."""

from __future__ import annotations

import posixpath
from pathlib import Path
from typing import TYPE_CHECKING

from fractal.language import manifest
from fractal.php._shared import _import_targets, _include, _mappings, _text, _uses
from fractal.treesitter import sources, walk

if TYPE_CHECKING:
    from tree_sitter import Node
    from fractal.language import Rewrite


_INCLUDES = {"include_expression", "include_once_expression", "require_expression", "require_once_expression"}
_CLASSES = {"class_declaration", "interface_declaration", "trait_declaration", "enum_declaration"}
_SCOPED = {"scoped_call_expression", "scoped_property_access_expression", "class_constant_access_expression"}


def _class_for_path(path: str, mappings: list[tuple[str, str]]) -> str | None:
    names = set()
    for prefix, base in mappings:
        relative = posixpath.relpath(path, base)
        if relative.startswith("../") or not relative.endswith(".php"):
            continue
        names.add(prefix + relative[:-4].replace("/", "\\"))
    if len(names) > 1:
        raise ValueError(f"ambiguous PSR-4 mapping for {path}")
    return next(iter(names), None)


def _reference(node: Node, source: bytes) -> bool:
    parent = node.parent
    if parent is None:
        return False
    if parent.type in {"named_type", "base_clause", "class_interface_clause", "use_declaration", "object_creation_expression", "catch_clause"}:
        return True
    if parent.type in _SCOPED or parent.type == "attribute":
        return parent.named_children[0] == node
    if parent.type == "binary_expression":
        operator = parent.child_by_field_name("operator")
        return operator is not None and _text(operator, source).lower() == "instanceof" and parent.child_by_field_name("right") == node
    return False


def _namespace(node: Node, source: bytes) -> str:
    name = node.child_by_field_name("name")
    return _text(name, source) if name is not None else ""


def rewrite(plan: Rewrite) -> None:
    context = plan.context
    files = set(context.files)
    diagnostics = []
    parsed = list(sources(context, "php", diagnostics))
    if diagnostics:
        raise ValueError("cannot rewrite malformed PHP")
    mappings_by_file: dict[str, list[tuple[str, str]]] = {}
    cached: dict[Path, list[tuple[str, str]]] = {}
    for file, _, _ in parsed:
        composer = manifest(context, file, "composer.json")
        if composer is not None and composer not in cached:
            cached[composer] = _mappings(context.root, composer)
        mappings_by_file[file] = cached[composer] if composer is not None else []

    changed: dict[str, str] = {}
    class_moves: dict[str, str] = {}
    for file, source, tree in parsed:
        if file not in plan.moves:
            continue
        declarations = [node for node in walk(tree) if node.type in _CLASSES and node.child_by_field_name("name") is not None]
        if not declarations:
            continue
        old = _class_for_path(file, mappings_by_file[file])
        if old is None:
            continue
        new = _class_for_path(plan.destination(file), mappings_by_file[file])
        if new is None:
            raise ValueError(f"destination has no PSR-4 mapping: {file}")
        class_name = declarations[0].child_by_field_name("name")
        if len(declarations) != 1 or class_name is None or _text(class_name, source) != old.rsplit("\\", 1)[-1]:
            raise ValueError(f"unsupported class declarations in {file}")
        if old.rpartition("\\")[0] != new.rpartition("\\")[0] and any(
            node.type == "function_definition" or (
                node.type == "const_declaration"
                and node.parent is not None and node.parent.type == "program"
            )
            for node in walk(tree)
        ):
            raise ValueError(f"cannot move namespace with functions or constants in {file}")
        if old in changed and changed[old] != new:
            raise ValueError(f"ambiguous PSR-4 class: {old}")
        changed[old] = new
        class_moves[file] = old

    for file, source, tree in parsed:
        mappings = mappings_by_file[file]
        namespaces = [node for node in tree.named_children if node.type == "namespace_definition"]
        if len(namespaces) > 1 or any(node.child_by_field_name("body") is not None for node in namespaces):
            raise ValueError(f"multiple or bracketed PHP namespaces in {file}")
        namespace = _namespace(namespaces[0], source) if namespaces else ""
        new_namespace = namespace
        if file in class_moves:
            old = class_moves[file]
            if old.rpartition("\\")[0] != namespace or not namespaces:
                raise ValueError(f"class namespace does not match PSR-4 path: {file}")
            new_namespace = changed[old].rpartition("\\")[0]
            name = namespaces[0].child_by_field_name("name")
            if name is None or not new_namespace:
                raise ValueError(f"cannot rewrite global namespace in {file}")
            if namespace != new_namespace:
                plan.replace(file, name.start_byte, name.end_byte, new_namespace)

        imports: dict[str, str] = {}
        for node in walk(tree):
            if node.type != "namespace_use_declaration":
                continue
            uses = _uses(node, source)
            for _, full, alias in uses:
                key = alias.lower()
                if key in imports:
                    raise ValueError(f"ambiguous PHP import alias in {file}: {alias}")
                imports[key] = full
            group = node.child_by_field_name("body")
            if group is None:
                for name, full, _ in uses:
                    if full in changed:
                        plan.replace(file, name.start_byte, name.end_byte, ("\\" if _text(name, source).startswith("\\") else "") + changed[full])
            elif any(full in changed for _, full, _ in uses):
                prefix_node = next(child for child in node.named_children if child.type == "namespace_name")
                prefix = _text(prefix_node, source).strip("\\")
                for name, full, _ in uses:
                    new = changed.get(full, full)
                    if not new.startswith(prefix + "\\"):
                        raise ValueError(f"cannot preserve grouped import in {file}")
                    if new != full:
                        plan.replace(file, name.start_byte, name.end_byte, new[len(prefix) + 1:])

        for node in walk(tree):
            if node.type in _INCLUDES:
                targets = _include(node, source, file, files, context.root)
                if len(targets) != 1:
                    raise ValueError(f"ambiguous or dynamic include in {file}")
                target = next(iter(targets))
                if target in plan.moves or file in plan.moves:
                    relative = posixpath.relpath(plan.destination(target), posixpath.dirname(plan.destination(file)) or ".")
                    if "'" in relative or "\\" in relative:
                        raise ValueError(f"unsupported include path in {file}")
                    value = node.named_children[0]
                    plan.replace(file, value.start_byte, value.end_byte, "__DIR__ . '/" + relative + "'")
            elif node.type == "object_creation_expression" and node.named_children and node.named_children[0].type not in {"name", "qualified_name", "relative_name", "anonymous_class"}:
                raise ValueError(f"dynamic class reference in {file}")
            elif node.type in _SCOPED and node.named_children and node.named_children[0].type not in {"name", "qualified_name", "relative_name"}:
                raise ValueError(f"dynamic class reference in {file}")
            elif node.type in {"string", "encapsed_string"} and _text(node, source)[1:-1].replace("\\\\", "\\").lstrip("\\") in changed:
                raise ValueError(f"dynamic class name in {file}")
            elif node.type in {"name", "qualified_name", "relative_name"} and _reference(node, source):
                raw = _text(node, source)
                if raw.lower() in {"self", "static", "parent"}:
                    continue
                parts = raw.lstrip("\\").split("\\")
                alias = imports.get(parts[0].lower()) if not raw.startswith("\\") else None
                if alias:
                    full = alias + (("\\" + "\\".join(parts[1:])) if len(parts) > 1 else "")
                    if full == alias:
                        continue
                elif raw.startswith("\\"):
                    full = raw[1:]
                elif raw.lower().startswith("namespace\\"):
                    full = "\\".join(filter(None, [namespace, raw[len("namespace\\"):]]))
                else:
                    full = "\\".join(filter(None, [namespace, raw]))
                new = changed.get(full, full)
                if new != full or (namespace != new_namespace and not alias and not raw.startswith("\\")):
                    targets = _import_targets(full, mappings, files, context.root)
                    if len(targets) != 1:
                        raise ValueError(f"unresolved or ambiguous class reference in {file}: {raw}")
                    plan.replace(file, node.start_byte, node.end_byte, "\\" + new)
