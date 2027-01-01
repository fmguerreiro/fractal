"""Discover Julia's literal source-relative includes and local modules."""

from __future__ import annotations

import posixpath
import re
from pathlib import PurePosixPath

from fractal.language import Discovery, FileRole, Language, Rewrite, ScanContext, is_owner
from fractal.treesitter import sources, walk


def classify(path: PurePosixPath) -> FileRole:
    owned = is_owner(path)
    return FileRole(owned, owned)


def discover(context: ScanContext) -> Discovery:
    diagnostics = []
    fixed = set()
    parsed = list(sources(context, "julia", diagnostics, fixed=fixed))
    files = set(context.files)
    roots = dict.fromkeys(context.files, context.directory.relative_to(context.root).as_posix())
    edges = []
    modules = {}
    for file, source, tree in parsed:
        modules[file] = {source[name.start_byte:name.end_byte].decode()
                         for n in tree.named_children if n.type == "module_definition"
                         and (name := n.child_by_field_name("name")) is not None}
    for file, source, tree in parsed:
        local = []
        imports = []
        for node in walk(tree):
            if node.type == "macro_identifier" and source[node.start_byte:node.end_byte] in {b"@__DIR__", b"@__FILE__"}:
                diagnostics.append({"file": file, "line": node.start_point.row + 1, "reason": "location-dependent Julia macro"})
            if node.type == "identifier" and source[node.start_byte:node.end_byte] in {b"eval", b"include_string"}:
                diagnostics.append({"file": file, "line": node.start_point.row + 1, "reason": "dynamic Julia code is unsupported"})
            if node.type == "identifier" and source[node.start_byte:node.end_byte] == b"include":
                parent = node.parent
                if parent is None or parent.type != "call_expression" or parent.named_children[0] != node:
                    diagnostics.append({"file": file, "line": node.start_point.row + 1, "reason": "unsupported or shadowed include"})
                    continue
                args = parent.named_children[1:]
                scope = parent.parent
                if scope is None or scope.type not in {"source_file", "module_definition"} or len(args) != 1 or args[0].type != "argument_list" or len(args[0].named_children) != 1:
                    diagnostics.append({"file": file, "line": node.start_point.row + 1, "reason": "include must be an unconditional literal call"})
                    continue
                literal = args[0].named_children[0]
                raw = source[literal.start_byte:literal.end_byte]
                if literal.type != "string_literal" or not re.fullmatch(rb'"[A-Za-z0-9_./-]+"', raw):
                    diagnostics.append({"file": file, "line": node.start_point.row + 1, "reason": "dynamic include path"})
                    continue
                name = raw[1:-1].decode()
                target = posixpath.normpath(posixpath.join(posixpath.dirname(file), name))
                if name.startswith("/") or target not in files:
                    diagnostics.append({"file": file, "line": node.start_point.row + 1, "reason": "unresolved local include"})
                    continue
                edges.append({"from": file, "to": target, "rewriteable": True,
                              "include_span": (literal.start_byte + 1, literal.end_byte - 1),
                              "include_path": name})
                local.append((scope, target, parent.start_byte))
            elif node.type in {"using_statement", "import_statement"}:
                imports.append(node)
        for node in imports:
            text = source[node.start_byte:node.end_byte]
            match = re.fullmatch(rb'(?:using|import)\s+\.([A-Za-z_][A-Za-z_0-9]*)(?:\s*:\s*[A-Za-z_][A-Za-z_0-9]*(?:\s*,\s*[A-Za-z_][A-Za-z_0-9]*)*)?\s*', text)
            scope = node.parent
            candidates = [target for parent, target, start in local if parent == scope and start < node.start_byte and match and match.group(1).decode() in modules.get(target, set())]
            if len(candidates) != 1:
                diagnostics.append({"file": file, "line": node.start_point.row + 1, "reason": "unsupported or ambiguous Julia module import"})
            else:
                edges.append({"from": file, "to": candidates[0], "rewriteable": True})
    return Discovery(roots, edges, diagnostics, fixed=fixed)


def rewrite(plan: Rewrite) -> None:
    if plan.discovery.diagnostics:
        raise ValueError(str(plan.discovery.diagnostics[0]))
    for edge in plan.discovery.edges:
        if "include_span" not in edge:
            continue
        file, target = edge["from"], edge["to"]
        source_dir = posixpath.dirname(plan.destination(file)) or "."
        if posixpath.normpath(posixpath.join(source_dir, edge["include_path"])) != plan.destination(target):
            name = posixpath.relpath(plan.destination(target), source_dir)
            start, end = edge["include_span"]
            plan.replace(file, start, end, name)


LANGUAGE = Language(name="julia", extensions=(".jl",), discover=discover, classify=classify, rewrite=rewrite)
