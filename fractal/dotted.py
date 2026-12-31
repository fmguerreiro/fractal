"""Relocate directory-backed dotted namespaces without changing source formatting."""

from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any, Callable

from fractal.inventory import list_sources
from fractal.treesitter import sources, walk

if TYPE_CHECKING:
    from tree_sitter import Node
    from fractal.packages import PackageSource
    from fractal.language import Rewrite


_IDENT = re.compile(r"^[A-Za-z_][A-Za-z_0-9]*$")
_NAME_NODES = {"identifier", "type_identifier"}
_DECLARATIONS = {"package_declaration", "package_header", "namespace_declaration",
                 "file_scoped_namespace_declaration"}
_IMPORTS = {"import_declaration", "import", "using_directive"}


def _new_name(old: str, source: str, destination: str,
              packages: dict[str, str], language: str) -> str:
    before = PurePosixPath(source).parts
    after = PurePosixPath(destination).parts
    common = 0
    while common < min(len(before), len(after)) and before[common] == after[common]:
        common += 1
    removed = before[common:]
    names = old.split(".")
    normalize = str.casefold if language == "csharp" else str
    if (not removed or len(names) < len(removed)
            or tuple(map(normalize, names[-len(removed):]))
            != tuple(map(normalize, removed))):
        raise ValueError(f"namespace {old} does not match directory {source}")
    result = names[:-len(removed)]
    for offset, part in enumerate(after[common:], start=common):
        directory = str(PurePosixPath(*after[:offset + 1]))
        known = packages.get(directory)
        candidate = result + [part]
        if known and [item.casefold() for item in known.split(".")] == [
                item.casefold() for item in candidate]:
            result = known.split(".")
        elif offset == len(after) - 1 and part.casefold() == removed[-1].casefold():
            result.append(names[-1])
        else:
            result.append(part)
    if not result or not all(_IDENT.fullmatch(part) for part in result):
        raise ValueError(f"unsupported destination namespace for {source}")
    return ".".join(result)


def relocate(plan: Rewrite, language: str, parse: Callable[[str, Node], PackageSource]) -> None:
    diagnostics: list[dict[str, Any]] = []
    entries = [(file, data, node, parse(file, node))
               for file, data, node in sources(plan.context, language, diagnostics)]
    if diagnostics:
        raise ValueError("cannot rewrite malformed source")
    by_file = {file: info for file, _, _, info in entries}
    mappings: dict[str, str] = {}
    symbols: dict[str, set[str]] = {}
    packages = {str(PurePosixPath(file).parent): info.name for file, info in by_file.items()}
    for unit, destination in plan.units.items():
        members = plan.discovery.members[unit]
        if not members or any(file not in by_file for file in members):
            raise ValueError(f"incomplete namespace move: {unit}")
        names = {by_file[file].name for file in members}
        if len(names) != 1 or not next(iter(names)):
            raise ValueError(f"ambiguous namespace in {unit}")
        old = names.pop()
        new = _new_name(old, unit, destination, packages, language)
        if old in mappings and mappings[old] != new:
            raise ValueError(f"namespace moved to multiple destinations: {old}")
        mappings[old] = new
        symbols[old] = set().union(*(by_file[file].symbols for file in members))
        if any(info.name == old and file not in members for file, info in by_file.items()):
            raise ValueError(f"namespace spans moved and unmoved files: {old}")
    for old, new in mappings.items():
        if any(info.name == new for info in by_file.values()) or new in mappings:
            raise ValueError(f"destination namespace already exists: {new}")
        if any(other != old and (old.startswith(other + ".") or other.startswith(old + "."))
               for other in mappings):
            raise ValueError("overlapping namespace moves")

    # A language scan cannot rewrite references in another source language.
    foreign = {".java", ".kt", ".kts", ".cs", ".scala", ".groovy", ".fs", ".fsx", ".vb"} - {
        "java": {".java"}, "kotlin": {".kt", ".kts"}, "csharp": {".cs"}}[language]
    foreign_files, _, _ = list_sources(plan.context.root, plan.context.root, tuple(foreign), check_excluded=True)
    trivia = rb"(?:\s|/\*[\s\S]*?\*/|//[^\n]*(?:\n|$))*"
    foreign_names = [
        re.compile(rb"\b" + (trivia + rb"\." + trivia).join(
            re.escape(part.encode()) for part in old.split(".")) + rb"\b")
        for old in mappings
    ]
    for file in foreign_files:
        data = (plan.context.root / file).read_bytes()
        if any(pattern.search(data) for pattern in foreign_names):
            raise ValueError(f"cross-language reference requires manual migration: {file}")

    def project(file: str) -> str | None:
        directory = (plan.context.root / file).parent
        while directory.is_relative_to(plan.context.root):
            if language == "csharp":
                markers = list(directory.glob("*.csproj"))
            else:
                markers = [directory / name for name in
                           ("pom.xml", "build.gradle", "build.gradle.kts")
                           if (directory / name).is_file()]
            if len(markers) > 1:
                raise ValueError(f"ambiguous project for {file}")
            if markers:
                return str(markers[0])
            directory = directory.parent
        return None

    projects = {project(file) for file in plan.moves}
    if len(projects) > 1:
        raise ValueError("namespace move spans projects")
    for source, destination in plan.moves.items():
        if project(source) != project(destination):
            raise ValueError(f"namespace move crosses projects: {source}")

    # New enclosing C# namespaces can shadow types or namespaces that were
    # previously resolved in an outer scope.
    enclosing_names: dict[str, set[str]] = {}
    if language == "csharp":
        scope_names: dict[str, set[str]] = {}
        for info in by_file.values():
            scope_names.setdefault(info.name, set()).update(info.symbols)
            parts = info.name.split(".")
            for index in range(1, len(parts)):
                scope_names.setdefault(".".join(parts[:index]), set()).add(parts[index])
        for old, new in mappings.items():
            old_parts, new_parts = old.split("."), new.split(".")
            old_scopes = {".".join(old_parts[:i]) for i in range(1, len(old_parts))}
            new_scopes = {".".join(new_parts[:i]) for i in range(1, len(new_parts))}
            enclosing_names[old] = set().union(*(scope_names.get(scope, set())
                                                  for scope in new_scopes - old_scopes))

    namespace_parts = {part for old in mappings for part in old.split(".")}
    imported_scopes = {
        reference.name for _, _, _, info in entries for reference in info.references
        if reference.kind in {"package", "either"}
    }

    for file, data, root, info in entries:
        moved = file in plan.moves
        nodes = list(walk(root))
        declarations = [node for node in nodes if node.type in _DECLARATIONS]
        if re.search(rb"\b(?:Class\s*\.\s*forName|Type\s*\.\s*GetType|Assembly\s*\.\s*Load)\s*\(", data):
            raise ValueError(f"dynamic type lookup requires manual migration: {file}")
        if moved and language == "csharp" and len(declarations) != 1:
            raise ValueError(f"nested namespaces require manual migration: {file}")
        if moved and language == "java":
            for node in root.named_children:
                if node.type in {"class_declaration", "interface_declaration", "enum_declaration",
                                 "record_declaration", "annotation_type_declaration"}:
                    modifiers = next((c for c in node.named_children if c.type == "modifiers"), None)
                    if modifiers is None or not re.search(rb"\bpublic\b", modifiers.text or b""):
                        raise ValueError(f"package-private Java declaration cannot be relocated: {file}")
        if moved and language == "kotlin":
            for node in root.named_children:
                if node.type in {"class_declaration", "object_declaration", "function_declaration",
                                 "property_declaration", "type_alias"}:
                    modifiers = next((c for c in node.named_children if c.type == "modifiers"), None)
                    if modifiers is not None and re.search(rb"\b(private|internal)\b", modifiers.text or b""):
                        raise ValueError(f"non-public Kotlin declaration cannot be relocated: {file}")
        for node in nodes:
            text = node.text or b""
            if ("string" in node.type or "character_literal" == node.type) and any(
                    old.encode() in text for old in mappings):
                raise ValueError(f"dynamic namespace reference requires manual migration: {file}")
            if node.type in _NAME_NODES:
                name = text.decode("utf-8")
                if (name.startswith(("`", "@")) and name.strip("`").removeprefix("@")
                        in namespace_parts):
                    raise ValueError(f"escaped namespace identifier requires manual migration: {file}")
        # Comments are extras in the grammars and may have language-specific types.
        # Keep the surrounding identifiers in one chain, then reject a nonliteral
        # namespace span rather than dropping the comment during replacement.
        leaves = []
        pending = [root]
        while pending:
            node = pending.pop()
            if "comment" in node.type:
                continue
            if node.children:
                pending.extend(reversed(node.children))
            else:
                leaves.append(node)
        scopes = set(imported_scopes)
        scope = info.name
        while scope:
            scopes.add(scope)
            scope = scope.rpartition(".")[0]
        relative_names = {
            old: [old[len(scope) + 1:].split(".") for scope in scopes
                  if old.startswith(scope + ".")]
            for old in mappings
        } if language == "csharp" else {}
        shadowed: set[str] = set()
        for node in nodes:
            if node.type in _DECLARATIONS | _IMPORTS:
                continue
            name = node.child_by_field_name("name")
            if name is None or name.type not in _NAME_NODES:
                continue
            ancestor = node.parent
            while ancestor is not None and ancestor.type not in _DECLARATIONS | _IMPORTS:
                ancestor = ancestor.parent
            if ancestor is None:
                shadowed.add((name.text or b"").decode("utf-8"))
            elif ancestor.type in {"namespace_declaration", "file_scoped_namespace_declaration"}:
                namespace_name = ancestor.child_by_field_name("name")
                if namespace_name is None or not (namespace_name.start_byte <= name.start_byte
                                                  and name.end_byte <= namespace_name.end_byte):
                    shadowed.add((name.text or b"").decode("utf-8"))
        protected = [node for node in nodes if node.type in _IMPORTS
                     and (language != "csharp" or node.parent == root)]
        protected += [name for node in declarations
                      if (name := node.child_by_field_name("name")) is not None]
        index = 0
        while index < len(leaves):
            first = leaves[index]
            if first.type not in _NAME_NODES:
                index += 1
                continue
            chain = [first]
            end = index + 1
            while (end + 1 < len(leaves) and leaves[end].type == "."
                   and leaves[end + 1].type in _NAME_NODES):
                chain.append(leaves[end + 1])
                end += 2
            parts = [(node.text or b"").decode("utf-8") for node in chain]
            if (moved and language == "csharp"
                    and parts[0].removeprefix("@") in enclosing_names[info.name]
                    and not (index and leaves[index - 1].type in {".", "?.", "::"})
                    and not any(node.start_byte <= first.start_byte < node.end_byte
                                for node in protected)):
                raise ValueError(f"enclosing namespace may change binding: {file}")
            # A chain following a member-access operator belongs to its receiver,
            # not to a namespace rooted at its first identifier.
            if index and leaves[index - 1].type in {".", "?."}:
                index = end
                continue
            for old, new in mappings.items():
                prefix = old.split(".")
                if language == "csharp" and parts[:len(prefix)] != prefix:
                    for relative in relative_names[old]:
                        if (parts[:len(relative)] == relative
                                and (len(parts) > len(relative)
                                     or any(node.type in _IMPORTS
                                            and node.start_byte <= first.start_byte < node.end_byte
                                            for node in nodes))):
                            raise ValueError(f"relative namespace reference requires manual migration: {file}")
                if parts[:len(prefix)] != prefix:
                    continue
                start, stop = chain[0].start_byte, chain[len(prefix) - 1].end_byte
                enclosing = [node for node in nodes if node.type in _IMPORTS
                             and node.start_byte <= start and stop <= node.end_byte]
                enclosing += [node for node in declarations
                              if (name := node.child_by_field_name("name")) is not None
                              and name.start_byte <= start and stop <= name.end_byte]
                enclosing += [node for node in declarations
                              if node.type in {"package_declaration", "package_header"}
                              and node.start_byte <= start and stop <= node.end_byte]
                declaration = any(node.type in _DECLARATIONS for node in enclosing)
                if language == "csharp" and not declaration:
                    scope = info.name
                    while scope:
                        if any(item.name == f"{scope}.{old}" for item in by_file.values()):
                            raise ValueError(f"relative namespace reference is ambiguous: {file}")
                        scope = scope.rpartition(".")[0]
                if declaration and (not moved or info.name != old):
                    raise ValueError(f"namespace prefix belongs to an unmoved declaration: {file}")
                if project(file) not in projects:
                    raise ValueError(f"namespace reference crosses projects: {file}")
                if len(parts) > len(prefix) and parts[len(prefix)] not in symbols[old]:
                    raise ValueError(f"unknown namespace member in {file}: {'.'.join(parts)}")
                if not enclosing and len(parts) == len(prefix):
                    raise ValueError(f"ambiguous namespace reference in {file}")
                if not enclosing and prefix[0] in shadowed:
                    raise ValueError(f"namespace qualification may be shadowed in {file}")
                if data[start:stop] != old.encode():
                    raise ValueError(f"comment or escape in namespace reference: {file}")
                plan.replace(file, start, stop, new)
                break
            index = end
