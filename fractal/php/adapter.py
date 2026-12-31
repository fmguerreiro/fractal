"""Discover Composer PSR-4 imports and literal PHP includes."""

from __future__ import annotations

import json
import posixpath
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, cast

from fractal.language import Discovery, FileRole, Language, ScanContext, is_owner, manifest
from fractal.treesitter import sources, walk

if TYPE_CHECKING:
    from tree_sitter import Node


def classify(path: PurePosixPath) -> FileRole:
    owned = (is_owner(path) and "vendor" not in path.parts[:-1]
             and not path.name.endswith("Test.php")
             and not path.name.lower().endswith(("_test.php", "_spec.php")))
    return FileRole(owns=owned, eligible=owned)


def _text(node: Node, source: bytes) -> str:
    return source[node.start_byte:node.end_byte].decode("utf-8")


def _inside(path: str) -> bool:
    return path not in ("", ".", "..") and not path.startswith(("../", "/"))


def _real_path(root: Path, path: str) -> bool:
    if not _inside(path):
        return False
    current = root
    for part in PurePosixPath(path).parts:
        current = current / part
        if current.is_symlink():
            return False
    return True


def _mappings(root: Path, composer: Path) -> list[tuple[str, str]]:
    data = cast(object, json.loads(composer.read_text(encoding="utf-8")))
    if not isinstance(data, dict):
        raise ValueError("invalid Composer manifest")
    data = cast(dict[str, object], data)
    mappings: list[tuple[str, str]] = []
    for section in ("autoload", "autoload-dev"):
        autoload = data.get(section, {})
        if not isinstance(autoload, dict):
            raise ValueError("invalid Composer PSR-4 mappings")
        psr4 = cast(dict[str, object], autoload).get("psr-4", {})
        if not isinstance(psr4, dict):
            raise ValueError("invalid Composer PSR-4 mappings")
        for prefix, value in cast(dict[object, object], psr4).items():
            if not isinstance(prefix, str) or (prefix and not prefix.endswith("\\")):
                raise ValueError("invalid Composer PSR-4 prefix")
            dirs = [value] if isinstance(value, str) else value
            if not isinstance(dirs, list):
                raise ValueError("invalid Composer PSR-4 directory")
            for directory in cast(list[object], dirs):
                if not isinstance(directory, str):
                    raise ValueError("invalid Composer PSR-4 directory")
                if "\\" in directory or "\0" in directory or directory.startswith("/"):
                    continue
                base = composer.parent.relative_to(root).as_posix()
                path = posixpath.normpath(posixpath.join(base, directory))
                if path == "." or _real_path(root, path):
                    mappings.append((prefix, path))
    return mappings


def _uses(node: Node, source: bytes) -> list[str]:
    group = node.child_by_field_name("body")
    prefix = ""
    if group is not None:
        names = [child for child in node.named_children if child.type == "namespace_name"]
        if not names:
            return []
        prefix = _text(names[0], source).strip("\\") + "\\"
    clauses = node.named_children if group is None else group.named_children
    result: list[str] = []
    for clause in clauses:
        if clause.type != "namespace_use_clause":
            continue
        raw = _text(clause, source).lstrip().lower()
        if raw.startswith(("function ", "const ")):
            continue
        names = [child for child in clause.named_children if child.type in ("name", "qualified_name")]
        if names:
            result.append(prefix + _text(names[0], source).lstrip("\\"))
    return result


def _import_targets(name: str, mappings: list[tuple[str, str]], files: set[str], root: Path) -> set[str]:
    # Composer tries shorter prefixes too when a more specific mapping does not contain the class.
    targets: set[str] = set()
    for prefix, base in mappings:
        if not name.startswith(prefix):
            continue
        suffix = name[len(prefix):].replace("\\", "/") + ".php"
        path = posixpath.normpath(posixpath.join(base, suffix))
        if path in files and _real_path(root, path):
            targets.add(path)
    return targets


def _literal(node: Node, source: bytes) -> str | None:
    raw = _text(node, source)
    if (node.type not in ("string", "encapsed_string") or len(raw) < 2 or raw[0] not in "\"'" or raw[-1] != raw[0]
            or "\\" in raw or any(child.type != "string_content" for child in node.named_children)):
        return None
    return raw[1:-1]


def _include(node: Node, source: bytes, file: str, files: set[str], root: Path) -> set[str]:
    children = node.named_children
    if len(children) != 1:
        return set()
    value = children[0]
    while value.type == "parenthesized_expression" and len(value.named_children) == 1:
        value = value.named_children[0]
    literal = _literal(value, source)
    bases = [".", posixpath.dirname(file)]
    if value.type == "binary_expression":
        left = value.child_by_field_name("left")
        right = value.child_by_field_name("right")
        operator = value.child_by_field_name("operator")
        if (left is None or right is None or operator is None or _text(left, source).upper() != "__DIR__"
                or _text(operator, source) != "."):
            return set()
        literal = _literal(right, source)
        if literal is None or not literal.startswith("/"):
            return set()
        literal = literal[1:]
        bases = [posixpath.dirname(file)]
    if not literal or literal.startswith("/") or "\0" in literal:
        return set()
    targets = {posixpath.normpath(posixpath.join(base, literal)) for base in bases}
    return {target for target in targets if target in files and _real_path(root, target)}


def discover(context: ScanContext) -> Discovery:
    roots = dict.fromkeys(context.files, context.directory.relative_to(context.root).as_posix())
    files = set(context.files)
    result = Discovery(roots, [], [])
    cached: dict[Path, list[tuple[str, str]] | str] = {}
    for file, source, tree in sources(context, "php", result.diagnostics, fixed=result.fixed):
        composer = manifest(context, file, "composer.json")
        mappings: list[tuple[str, str]] = []
        if composer is not None:
            if composer not in cached:
                try:
                    cached[composer] = _mappings(context.root, composer)
                except (OSError, ValueError) as error:
                    cached[composer] = str(error)
            item = cached[composer]
            if isinstance(item, str):
                result.diagnostics.append({"file": file, "line": 1, "reason": f"invalid Composer manifest: {item}"})
            else:
                mappings = item
        for node in walk(tree):
            if node.type == "namespace_use_declaration":
                for name in _uses(node, source):
                    targets = _import_targets(name, mappings, files, context.root)
                    if len(targets) == 1:
                        result.edges.append({"from": file, "to": next(iter(targets)), "rewriteable": True})
                    elif targets or any(name.startswith(prefix) for prefix, _ in mappings):
                        result.fixed.update(targets)
                        reason = "ambiguous" if targets else "unresolved"
                        result.diagnostics.append({"file": file, "line": node.start_point.row + 1,
                                                   "reason": f"{reason} PSR-4 import: {name}"})
            elif node.type in {"include_expression", "include_once_expression", "require_expression", "require_once_expression"}:
                targets = _include(node, source, file, files, context.root)
                if len(targets) == 1:
                    result.edges.append({"from": file, "to": next(iter(targets)), "rewriteable": True})
                else:
                    result.fixed.update(targets)
                    result.diagnostics.append({"file": file, "line": node.start_point.row + 1,
                                               "reason": "ambiguous, dynamic, or unresolved include"})
    return result


LANGUAGE = Language(name="php", extensions=(".php",), discover=discover, classify=classify)
