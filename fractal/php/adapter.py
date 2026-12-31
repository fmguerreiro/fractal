"""Discover Composer PSR-4 imports and literal PHP includes."""

from __future__ import annotations

from pathlib import Path, PurePosixPath

from fractal.language import Discovery, FileRole, Language, ScanContext, is_owner, manifest
from fractal.php._shared import _import_targets, _include, _mappings, _uses
from fractal.treesitter import sources, walk


def classify(path: PurePosixPath) -> FileRole:
    owned = (is_owner(path) and "vendor" not in path.parts[:-1]
             and not path.name.endswith("Test.php")
             and not path.name.lower().endswith(("_test.php", "_spec.php")))
    return FileRole(owns=owned, eligible=owned)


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
                for _, name, _ in _uses(node, source):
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


from fractal.php.rewrite import rewrite

LANGUAGE = Language(name="php", extensions=(".php",), discover=discover, classify=classify,
                    rewrite=rewrite, manifests=("composer.json",))
