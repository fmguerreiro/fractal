"""Discover Dart library references without evaluating the project."""

from __future__ import annotations

import posixpath
import re
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from fractal.language import Discovery, FileRole, Language, ScanContext, is_owner, manifest
from fractal.treesitter import sources, walk

if TYPE_CHECKING:
    from tree_sitter import Node


_NAME = re.compile(r"^name:\s*(?:([a-z][a-z0-9_]*)|'([a-z][a-z0-9_]*)'|\"([a-z][a-z0-9_]*)\")\s*(?:#.*)?$")


def classify(path: PurePosixPath) -> FileRole:
    owned = is_owner(path) and not path.name.endswith("_test.dart")
    return FileRole(owns=owned, eligible=owned)


def _package(path: Path, root: Path) -> tuple[str, str] | None:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return None
    names = [match for line in lines if (match := _NAME.fullmatch(line)) is not None]
    # Duplicate or complex declarations are not a reliable package identity.
    declarations = [line for line in lines if line.startswith("name:")]
    if len(names) != 1 or len(declarations) != 1:
        return None
    return next(value for value in names[0].groups() if value is not None), path.parent.relative_to(root).as_posix()


def _literal(node: Node, source: bytes) -> str:
    raw = source[node.start_byte:node.end_byte]
    if (len(raw) < 2 or raw[:1] not in (b"'", b'"') or raw[-1:] != raw[:1]
            or raw[:1] in raw[1:-1] or b"\\" in raw or b"$" in raw):
        raise ValueError("unsupported Dart URI")
    return raw[1:-1].decode("utf-8")


def _target(file: str, uri: str, package: tuple[str, str] | None) -> str:
    if not uri or any(char in uri for char in "?#%\\\0"):
        raise ValueError(f"unsupported Dart URI: {uri}")
    if uri.startswith("package:"):
        name, separator, relative = uri[len("package:"):].partition("/")
        if package is None:
            raise ValueError(f"cannot resolve package URI without a valid pubspec.yaml: {uri}")
        if not separator or name != package[0]:
            raise ValueError(f"unsupported external package URI: {uri}")
        if not relative or any(part in ("", ".", "..") for part in relative.split("/")):
            raise ValueError(f"unsupported package URI: {uri}")
        return posixpath.normpath(posixpath.join(package[1], "lib", relative))
    if ":" in uri or uri.startswith("/"):
        raise ValueError(f"unsupported Dart URI: {uri}")
    return posixpath.normpath(posixpath.join(posixpath.dirname(file), uri))


def discover(context: ScanContext) -> Discovery:
    roots = dict.fromkeys(context.files, context.directory.relative_to(context.root).as_posix())
    edges: list[dict[str, Any]] = []
    diagnostics: list[dict[str, Any]] = []
    fixed: set[str] = set()
    packages: dict[Path, tuple[str, str] | None] = {}
    for file, source, root in sources(context, "dart", diagnostics, fixed=fixed):
        for node in root.named_children:
            if node.type not in ("import_or_export", "part_directive", "part_of_directive"):
                continue
            part = node.type != "import_or_export"
            if part:
                fixed.add(file)
            descendants = list(walk(node))
            literals = [child for child in descendants if child.type == "uri"]
            conditional = any(child.type == "configuration_uri" for child in descendants)
            if conditional:
                diagnostics.append({"file": file, "line": node.start_point.row + 1,
                                    "reason": "conditional Dart URI is unsupported"})
                fixed.add(file)
            for literal in literals:
                try:
                    uri = _literal(literal, source)
                    path = manifest(context, file, "pubspec.yaml") if uri.startswith("package:") else None
                    if path is not None and path not in packages:
                        packages[path] = _package(path, context.root)
                    target = _target(file, uri, packages[path] if path else None)
                    if target not in roots:
                        raise ValueError(f"unresolved local Dart URI: {uri}")
                except ValueError as error:
                    diagnostics.append({"file": file, "line": literal.start_point.row + 1, "reason": str(error)})
                    continue
                if part or conditional:
                    fixed.add(target)
                if not conditional:
                    edges.append({"from": file, "to": target, "rewriteable": not part,
                                  **({"ownership": False} if part else {})})
    edges.sort(key=lambda edge: (edge["from"], edge["to"]))
    diagnostics.sort(key=lambda issue: (issue["file"], issue["line"], issue["reason"]))
    return Discovery(roots, edges, diagnostics, fixed=fixed)


LANGUAGE = Language(name="dart", extensions=(".dart",), discover=discover, classify=classify)
