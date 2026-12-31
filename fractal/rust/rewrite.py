"""Move explicitly declared Rust modules and update their use paths."""

from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from fractal.rust._syntax import _imports, _text
from fractal.treesitter import sources, walk

if TYPE_CHECKING:
    from tree_sitter import Node

    from fractal.language import Rewrite


def rewrite(plan: Rewrite) -> None:
    diagnostics = []
    parsed = {file: (source, tree) for file, source, tree in sources(plan.context, "rust", diagnostics)}
    if diagnostics:
        raise ValueError("cannot rewrite Rust files with parse errors")

    # The discovery edges identify the actual out-of-line declarations.  Inline
    # modules still need identities of their own for resolving relative paths.
    declarations = {(edge["from"], edge["to"]) for edge in plan.discovery.edges
                    if edge.get("declaration")}
    targets = {target for _, target in declarations}
    modules: dict[tuple[str, tuple[str, ...]], tuple[str, PurePosixPath, Node]] = {}
    identities: dict[str, set[tuple[str, tuple[str, ...]]]] = {}
    uses: list[tuple[str, str, tuple[str, ...], Node, bytes]] = []
    other_paths: list[tuple[str, Node, bytes]] = []
    macros: list[tuple[str, Node, bytes]] = []
    attributes_seen: list[tuple[str, Node, bytes]] = []
    records: dict[str, tuple[str, tuple[str, ...], str, Node, tuple[Node, ...]]] = {}

    def visit(
        crate: str, file: str, module: tuple[str, ...], directory: PurePosixPath,
        body: Node, source: bytes, register: bool = False,
    ) -> None:
        if register:
            key = (crate, module)
            if key in modules:
                raise ValueError("ambiguous Rust module identity")
            modules[key] = (file, directory, body)
            identities.setdefault(file, set()).add((crate, module))
        attributes = []
        for node in body.named_children:
            if node.is_extra:
                continue
            if node.type in {"attribute_item", "inner_attribute_item"}:
                attributes_seen.append((file, node, source))
                if node.type == "attribute_item":
                    attributes.append(node)
                continue
            if node.type == "mod_item":
                if file in plan.moves:
                    for child in node.named_children:
                        if child.type == "visibility_modifier" and _text(child, source) not in {"pub", "pub(crate)"}:
                            raise ValueError("relocation changes restricted Rust item visibility")
                name_node = node.child_by_field_name("name")
                if name_node is None:
                    raise ValueError("unsupported Rust module declaration")
                name = _text(name_node, source)
                if name.startswith("r#"):
                    raise ValueError("cannot rewrite raw Rust module declarations")
                child = module + (name,)
                inner = node.child_by_field_name("body")
                if inner is not None:
                    visit(crate, file, child, directory / name, inner, source, register=True)
                else:
                    candidates = [str(directory / (name + ".rs")), str(directory / name / "mod.rs")]
                    matches = [candidate for candidate in candidates if (file, candidate) in declarations]
                    if len(matches) != 1:
                        raise ValueError("unresolved Rust module declaration")
                    target = matches[0]
                    if target in records:
                        raise ValueError("Rust module has multiple declarations")
                    records[target] = (crate, module, file, node, tuple(attributes))
                    child_source, child_tree = parsed[target]
                    visit(crate, target, child, directory / name, child_tree, child_source, register=True)
            elif node.type == "use_declaration":
                uses.append((crate, file, module, node, source))
            elif node.type in {"macro_invocation", "macro_definition"}:
                macros.append((file, node, source))
            else:
                if node.type in {"scoped_identifier", "scoped_type_identifier", "super"}:
                    other_paths.append((file, node, source))
                if file in plan.moves and node.type == "visibility_modifier":
                    visibility = _text(node, source)
                    if visibility not in {"pub", "pub(crate)"}:
                        raise ValueError("relocation changes restricted Rust item visibility")
                visit(crate, file, module, directory, node, source)
            attributes = []

    for root in sorted(set(parsed) - targets):
        source, tree = parsed[root]
        visit(root, root, (), PurePosixPath(root).parent, tree, source, register=True)
    if any(file not in identities for file in parsed):
        raise ValueError("unreachable or cyclic Rust module")
    # Inline modules share their file and are deliberately excluded here.
    for ids in identities.values():
        if len({crate for crate, _ in ids}) > 1:
            raise ValueError("Rust file belongs to multiple crates")

    moved: dict[tuple[str, tuple[str, ...]], tuple[str, ...]] = {}
    insertions: dict[str, list[bytes]] = {}
    for file, destination in plan.moves.items():
        if file not in records or file.endswith("/mod.rs"):
            raise ValueError("unsupported Rust module layout")
        crate, old_parent, declaration_file, node, attributes = records[file]
        if attributes:
            raise ValueError("cannot relocate an attributed Rust module")
        preceding = node.prev_named_sibling
        if preceding is not None and preceding.type in {"line_comment", "block_comment"}:
            text = _text(preceding, parsed[declaration_file][0]).lstrip()
            if text.startswith(("///", "/**", "//! ", "/*!")):
                raise ValueError("cannot relocate a documented Rust module")
        name_node = node.child_by_field_name("name")
        if name_node is None:
            raise ValueError("unsupported Rust module declaration")
        old_name = _text(name_node, parsed[declaration_file][0])
        old = old_parent + (old_name,)
        path = PurePosixPath(destination)
        if path.name != old_name + ".rs":
            raise ValueError("Rust module relocation must retain its name")
        parents = [(module, entry) for (owner, module), entry in modules.items()
                   if owner == crate and entry[1] == path.parent and entry[2].type == "source_file"]
        if len(parents) != 1:
            raise ValueError("Rust destination must be an existing module file")
        new_parent, (parent_file, _, _) = parents[0]
        if len(new_parent) != len(old_parent) + 1 or new_parent[:-1] != old_parent:
            raise ValueError("Rust module can only move into a sibling module")
        if parent_file in plan.moves or declaration_file in plan.moves:
            raise ValueError("moving Rust declaration owners is unsupported")
        if any(owner == crate and name[:len(old)] == old and entry[0] != file
               for (owner, name), entry in modules.items()):
            raise ValueError("moving Rust modules with external child files is unsupported")
        parent_record = records.get(parent_file)
        if parent_record is None or parent_record[4]:
            raise ValueError("unsupported destination module declaration")
        parent_source = parsed[parent_record[2]][0]
        parent_visibility = next((_text(n, parent_source) for n in parent_record[3].named_children
                                  if n.type == "visibility_modifier"), "")
        source = parsed[declaration_file][0]
        visibility = next((_text(n, source) for n in node.named_children
                           if n.type == "visibility_modifier"), "")
        if visibility not in {"", "pub", "pub(crate)"}:
            raise ValueError("unsupported Rust module visibility")
        # A private sibling is visible throughout the old parent's subtree;
        # pub(super) on the inserted declaration preserves that same scope.
        if visibility == "pub" and parent_visibility != "pub":
            raise ValueError("destination would narrow public Rust module visibility")
        if visibility == "pub(crate)" and parent_visibility not in {"pub", "pub(crate)"}:
            raise ValueError("destination would narrow crate-visible Rust module visibility")
        declaration = source[node.start_byte:node.end_byte]
        if not visibility:
            declaration = b"pub(super) " + declaration
        insertions.setdefault(parent_file, []).append(declaration)
        plan.replace(declaration_file, node.start_byte, node.end_byte, b"")
        moved[(crate, old)] = new_parent + (old_name,)

    names = {old[-1] for _, old in moved}
    location_macro = r"\b(?:include|include_str|include_bytes|file|module_path)\s*!"
    for file, node, source in attributes_seen:
        text = _text(node, source)
        if (any(re.search(r"\b" + re.escape(name) + r"\b", text) for name in names)
                or (file in plan.moves and
                    (re.search(r"\b(?:super|path)\b", text)
                     or re.search(location_macro, text)))):
            raise ValueError("Rust attribute may refer to a relocated module")
    for file, node, source in macros:
        text = _text(node, source)
        if (any(re.search(r"\b" + re.escape(name) + r"\b", text) for name in names)
                or (file in plan.moves and
                    (re.search(r"\bsuper\b", text) or re.search(location_macro, text)))):
            raise ValueError("Rust macro may refer to a relocated module or file")
    for file, node, source in other_paths:
        if (any(child.type in {"identifier", "type_identifier"} and _text(child, source).removeprefix("r#") in names
                for child in walk(node))
                or (file in plan.moves and node.type == "super")):
            raise ValueError("Rust paths outside use declarations cannot be rewritten safely")

    def mapped(crate: str, path: tuple[str, ...]) -> tuple[str, ...]:
        matches = [(old, new) for (owner, old), new in moved.items()
                   if owner == crate and path[:len(old)] == old]
        if not matches:
            return path
        old, new = max(matches, key=lambda pair: len(pair[0]))
        return new + path[len(old):]

    for crate, file, module, node, source in uses:
        argument = node.child_by_field_name("argument")
        if argument is None:
            raise ValueError("unsupported Rust use declaration")
        paths = _imports(argument, source)
        replacements = []
        for path in paths:
            if not path or path[0] not in {"crate", "self", "super"}:
                raise ValueError("non-explicit Rust use path")
            base = () if path[0] == "crate" else module
            rest = path[1:]
            if path[0] == "super":
                rest = path
                while rest and rest[0] == "super":
                    if not base:
                        raise ValueError("Rust use path escapes crate")
                    base, rest = base[:-1], rest[1:]
            absolute = base + rest
            updated = mapped(crate, absolute)
            if updated != absolute or (path[0] != "crate" and mapped(crate, module) != module):
                replacements.append((path, updated))
        if not replacements:
            continue
        # Grouped paths share prefixes; splitting them would lose comments and
        # can change alias semantics. Refuse rather than reconstruct them.
        if len(paths) != 1 or argument.type in {"scoped_use_list", "use_list"}:
            raise ValueError("cannot safely rewrite grouped Rust use paths")
        updated = replacements[0][1]
        alias = argument.child_by_field_name("alias") if argument.type == "use_as_clause" else None
        binding = _text(alias, source).removeprefix("r#") if alias is not None else updated[-1]
        if (argument.type != "use_wildcard" and mapped(crate, module) == updated[:-1]
                and binding == updated[-1]
                and any(owner == crate and new == updated for (owner, _), new in moved.items())):
            raise ValueError("Rust use conflicts with relocated module declaration")
        part = argument
        if part.type == "use_as_clause":
            part = part.child_by_field_name("path")
        elif part.type == "use_wildcard":
            part = next((n for n in part.named_children if not n.is_extra), None)
        if part is None or part.type not in {"identifier", "scoped_identifier", "crate", "self", "super"}:
            raise ValueError("unsupported Rust use path")
        if source.find(b"r#", part.start_byte, part.end_byte) != -1:
            raise ValueError("cannot rewrite raw identifiers in Rust use paths")
        if any(child.is_extra for child in walk(part)):
            raise ValueError("cannot rewrite a commented Rust use path")
        plan.replace(file, part.start_byte, part.end_byte, "::".join(("crate", *replacements[0][1])))

    for file, declarations_to_add in insertions.items():
        source = parsed[file][0]
        newline = b"\r\n" if b"\r\n" in source else b"\n"
        prefix = b"" if not source or source.endswith(b"\n") else newline
        plan.replace(file, len(source), len(source),
                     prefix + newline.join(declarations_to_add) + newline)
