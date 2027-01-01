"""Discover Fortran modules and conservative literal INCLUDE references."""

from __future__ import annotations

import posixpath
import re
from pathlib import PurePosixPath

from fractal.language import Discovery, FileRole, Language, Rewrite, ScanContext, is_owner
from fractal.treesitter import parser, walk


def classify(path: PurePosixPath) -> FileRole:
    owned = is_owner(path)
    return FileRole(owned, owned)


def _parsed(context, diagnostics, fixed):
    syntax = parser("fortran")
    for file in context.files:
        data = (context.root / file).read_bytes()
        # INCLUDE fragments are parsed as a module specification part. Other
        # kinds of fragments are refused rather than parsed in the wrong context.
        prefix = b"module fractal_include\n" if file.endswith(".inc") else b""
        source = prefix + data + (b"\nend module fractal_include\n" if prefix else b"")
        tree = syntax.parse(source).root_node
        if tree.has_error:
            error = next((n for n in walk(tree) if n.is_error or n.is_missing), tree)
            diagnostics.append({"file": file, "line": max(1, error.start_point.row + 1 - bool(prefix)),
                                "reason": "malformed or unsupported Fortran syntax"})
            fixed.add(file)
        else:
            yield file, source, tree, len(prefix)


def _include(file, source, node, offset, root, files):
    literal = node.child_by_field_name("path")
    raw = source[literal.start_byte:literal.end_byte] if literal else b""
    if not re.fullmatch(rb"(['\"])[A-Za-z0-9_./-]+\1", raw):
        raise ValueError("unsupported INCLUDE path")
    name = raw[1:-1].decode()
    target = posixpath.normpath(posixpath.join(posixpath.dirname(file), name))
    root_target = posixpath.normpath(posixpath.join(root, name))
    if name.startswith("/") or target != root_target or target not in files:
        raise ValueError("INCLUDE search base is ambiguous or unresolved")
    return target, literal.start_byte + 1 - offset, literal.end_byte - 1 - offset, name


def discover(context: ScanContext) -> Discovery:
    diagnostics = []
    fixed = set()
    parsed = list(_parsed(context, diagnostics, fixed))
    root = context.directory.relative_to(context.root).as_posix()
    roots = dict.fromkeys(context.files, root)
    files = set(context.files)
    modules = {}
    edges = []
    for file, source, tree, offset in parsed:
        for node in walk(tree):
            if node.type == "module_statement" and node.start_byte >= offset:
                names = [n for n in node.named_children if n.type == "name"]
                if len(names) == 1:
                    name = source[names[0].start_byte:names[0].end_byte].decode().lower()
                    modules.setdefault(name, []).append(file)
    for file, source, tree, offset in parsed:
        if re.search(rb'(?m)^\s*#', source):
            diagnostics.append({"file": file, "line": 1, "reason": "preprocessed Fortran is unsupported"})
        for node in walk(tree):
            text = source[node.start_byte:node.end_byte]
            line = max(1, node.start_point.row + 1 - bool(offset))
            if node.type == "submodule_statement":
                diagnostics.append({"file": file, "line": line, "reason": "Fortran submodules are unsupported"})
            elif node.type == "use_statement":
                names = [n for n in node.named_children if n.type == "module_name"]
                if len(names) != 1:
                    diagnostics.append({"file": file, "line": line, "reason": "unsupported USE statement"})
                    continue
                name = source[names[0].start_byte:names[0].end_byte].decode().lower()
                if re.match(rb'use\s*,\s*intrinsic\s*::', text, re.I):
                    continue
                candidates = modules.get(name, [])
                if len(candidates) != 1:
                    diagnostics.append({"file": file, "line": line, "reason": f"unresolved or ambiguous Fortran module: {name}"})
                elif candidates[0] != file:
                    edges.append({"from": file, "to": candidates[0], "rewriteable": True})
            elif node.type == "include_statement":
                try:
                    target, start, end, name = _include(file, source, node, offset, root, files)
                    edges.append({"from": file, "to": target, "rewriteable": True,
                                  "include_span": (start, end), "include_path": name})
                except ValueError as error:
                    diagnostics.append({"file": file, "line": line, "reason": str(error)})
    return Discovery(roots, edges, diagnostics, fixed=fixed)


def rewrite(plan: Rewrite) -> None:
    if plan.discovery.diagnostics:
        raise ValueError(str(plan.discovery.diagnostics[0]))
    root = plan.context.directory.relative_to(plan.context.root).as_posix()
    for edge in plan.discovery.edges:
        if "include_span" not in edge:
            continue
        file, target = edge["from"], edge["to"]
        source_dir = posixpath.dirname(plan.destination(file)) or "."
        if source_dir != root:
            raise ValueError("Fortran INCLUDE search base changes when its source moves")
        if posixpath.normpath(posixpath.join(source_dir, edge["include_path"])) != plan.destination(target):
            name = posixpath.relpath(plan.destination(target), source_dir)
            start, end = edge["include_span"]
            plan.replace(file, start, end, name)


LANGUAGE = Language(name="fortran", extensions=(".f90", ".f95", ".f03", ".f08", ".inc"), discover=discover, classify=classify, rewrite=rewrite)
