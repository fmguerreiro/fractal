"""Discover explicit Rust module declarations and local imports."""

from __future__ import annotations

import ast
import posixpath
import re
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from fractal.language import Discovery, FileRole, Language, ScanContext, default_private_directory, is_owner
from fractal.treesitter import sources, walk

if TYPE_CHECKING:
    from tree_sitter import Node


def classify(path: PurePosixPath) -> FileRole:
    owned = is_owner(path) and not path.name.endswith("_test.rs")
    return FileRole(owns=owned, eligible=owned and path.name != "mod.rs")


def _private_directory(consumer: PurePosixPath) -> PurePosixPath:
    if consumer.name in {"mod.rs", "lib.rs", "main.rs"}:
        return consumer.parent
    return default_private_directory(consumer)


def _test_attribute(attribute: str) -> bool:
    return bool(re.fullmatch(r"#!?\s*\[\s*(?:test|cfg\s*\(\s*test\s*\))\s*\]", attribute))


def _text(node: Node, source: bytes) -> str:
    return source[node.start_byte:node.end_byte].decode("utf-8")


def _attribute(node: Node, source: bytes) -> str:
    parts = []
    start = node.start_byte
    for child in walk(node):
        if child.is_extra and child.start_byte >= start:
            parts.append(source[start:child.start_byte])
            start = child.end_byte
    parts.append(source[start:node.end_byte])
    return b" ".join(parts).decode("utf-8")


def _imports(node: Node, source: bytes, prefix: tuple[str, ...] = ()) -> list[tuple[str, ...]]:
    if node.type == "scoped_use_list":
        path = node.child_by_field_name("path")
        group = node.child_by_field_name("list")
        if path is None or group is None:
            raise ValueError("unsupported Rust use declaration")
        return _imports(group, source, prefix + tuple(_text(path, source).split("::")))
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
        parts = tuple(_text(node, source).split("::"))
        if parts == ("self",) and prefix:
            return [prefix]
        return [prefix + parts]
    raise ValueError("unsupported Rust use declaration")


def discover(context: ScanContext) -> Discovery:
    files = set(context.files)
    root_name = context.directory.relative_to(context.root).as_posix()
    roots = dict.fromkeys(context.files, root_name)
    edges: list[dict[str, Any]] = []
    diagnostics: list[dict[str, Any]] = []
    parsed = {file: (source, node) for file, source, node in sources(context, "rust", diagnostics)}
    fixed = files.difference(parsed)

    # A crate may include a file already reached from another crate. Keep separate
    # module indexes and pin files with more than one possible module identity.
    indexes: dict[str, dict[tuple[str, ...], set[str]]] = {}
    memberships: dict[str, set[str]] = {}
    uses: list[tuple[str, str, tuple[str, ...], Node, bytes, bool]] = []

    def issue(file: str, node: Node, reason: str) -> None:
        diagnostics.append({"file": file, "line": node.start_point.row + 1, "reason": reason})

    def visit(crate: str, file: str, module: tuple[str, ...], directory: PurePosixPath,
              body: Node, source: bytes, stack: frozenset[str], test_context: bool = False) -> None:
        if body.type == "source_file":
            memberships.setdefault(file, set()).add(crate)
            if test_context:
                fixed.add(file)
        if body.type in {"source_file", "declaration_list"}:
            indexes[crate].setdefault(module, set()).add(file)
        attributes: list[str] = []
        for node in body.named_children:
            if node.is_extra:
                continue
            if node.type == "inner_attribute_item":
                if _test_attribute(_attribute(node, source)):
                    test_context = True
                    if body.type == "source_file":
                        fixed.add(file)
                continue
            if node.type == "attribute_item":
                attributes.append(_attribute(node, source))
                continue
            is_test = test_context or any(_test_attribute(a) for a in attributes)
            if node.type == "mod_item":
                name_node = node.child_by_field_name("name")
                if name_node is None:
                    issue(file, node, "unsupported Rust module declaration")
                    attributes = []
                    continue
                name = _text(name_node, source)
                child_module = module + (name,)
                inner = node.child_by_field_name("body")
                conditional_attributes = [a for a in attributes
                                          if re.match(r"#\s*\[\s*(?:path|cfg|cfg_attr)\b", a)]
                if any(not _test_attribute(a) for a in conditional_attributes):
                    issue(file, node, "conditional or path-attributed Rust module is unsupported")
                    fixed.add(file)
                    candidates = (str(directory / (name + ".rs")), str(directory / name / "mod.rs"))
                    fixed.update(candidate for candidate in candidates if candidate in files)
                    for attribute in attributes:
                        if not re.search(r"\bpath\s*=", attribute):
                            continue
                        matches = re.findall(r'\bpath\s*=\s*("(?:[^"\\]|\\.)*")', attribute)
                        if not matches or len(matches) != len(re.findall(r'\bpath\s*=', attribute)):
                            fixed.update(files)
                            continue
                        for match in matches:
                            try:
                                target = PurePosixPath(posixpath.normpath(str(directory / ast.literal_eval(match))))
                            except (ValueError, SyntaxError):
                                fixed.update(files)
                                continue
                            subtree = target.parent if target.name == "mod.rs" else target.with_suffix("")
                            fixed.update(candidate for candidate in files
                                         if PurePosixPath(candidate) == target
                                         or subtree in PurePosixPath(candidate).parents)
                elif inner is not None:
                    visit(crate, file, child_module, directory / name, inner, source, stack, is_test)
                else:
                    candidates = [candidate for candidate in
                                  (str(directory / (name + ".rs")), str(directory / name / "mod.rs"))
                                  if candidate in files]
                    if len(candidates) != 1 or candidates[0] not in parsed or candidates[0] in stack:
                        issue(file, node, "ambiguous or unresolved Rust module: " + name)
                        fixed.update(candidates)
                        fixed.add(file)
                    else:
                        target = candidates[0]
                        edges.append({"from": file, "to": target, "rewriteable": True, "ownership": False})
                        child_dir = directory / name
                        child_source, child_tree = parsed[target]
                        visit(crate, target, child_module, child_dir, child_tree, child_source, stack | {target}, is_test)
            elif node.type == "use_declaration":
                if not is_test and any(re.match(r"#\s*\[\s*(?:cfg|cfg_attr)\b", a) for a in attributes):
                    issue(file, node, "conditional Rust use is treated as an unconditional dependency")
                    fixed.add(file)
                uses.append((crate, file, module, node, source, is_test))
            else:
                visit(crate, file, module, directory, node, source, stack, is_test)
            attributes = []

    def start(file: str) -> None:
        if file not in parsed:
            return
        fixed.add(file)
        indexes[file] = {}
        source, tree = parsed[file]
        visit(file, file, (), PurePosixPath(file).parent, tree, source, frozenset({file}))

    # Cargo's conventional crate entry points, including integration targets.
    candidates = [file for file in sorted(parsed) if PurePosixPath(file).name in {"lib.rs", "main.rs"}
                  or PurePosixPath(file).parent.as_posix() in {"src/bin", "examples", "tests", "benches"}]
    for file in candidates:
        start(file)
    for file in sorted(parsed):
        if file not in memberships:
            start(file)

    for file, crates in memberships.items():
        if len(crates) > 1:
            fixed.add(file)
            diagnostics.append({"file": file, "line": 1, "reason": "Rust file belongs to multiple crates"})

    for crate, file, module, node, source, test_context in uses:
        argument = node.child_by_field_name("argument")
        if argument is None:
            issue(file, node, "unsupported Rust use declaration")
            continue
        try:
            paths = _imports(argument, source)
        except ValueError as error:
            issue(file, node, str(error))
            continue
        for path in paths:
            if not path or path[0] not in {"crate", "self", "super"}:
                issue(file, node, "unsupported non-explicit Rust use path")
                if path:
                    fixed.update(indexes[crate].get((path[0],), set()))
                continue
            base: tuple[str, ...] = () if path[0] == "crate" else module
            rest = path[1:]
            if path[0] == "super":
                rest = path
                while rest and rest[0] == "super":
                    if not base:
                        break
                    base, rest = base[:-1], rest[1:]
                if rest and rest[0] == "super":
                    issue(file, node, "Rust use path escapes crate")
                    continue
            full = base + rest
            index = indexes[crate]
            target: set[str] = set()
            if not full:
                target = index.get((), set())
            for length in range(len(full), 0, -1):
                if full[:length] in index:
                    target = index[full[:length]]
                    break
            if not target:
                issue(file, node, "unresolved local Rust use: " + "::".join(path))
            elif len(target) > 1 or any(len(memberships[t]) > 1 for t in target):
                fixed.update(target)
                issue(file, node, "ambiguous local Rust use: " + "::".join(path))
            else:
                destination = next(iter(target))
                if destination != file:
                    edges.append({"from": file, "to": destination, "rewriteable": True,
                                  "ownership": not test_context})
    return Discovery(roots, edges, diagnostics, fixed=fixed)


LANGUAGE = Language(name="rust", extensions=(".rs",), discover=discover, classify=classify,
                    private_directory=_private_directory)
