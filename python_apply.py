"""Preflight and apply Python-only file moves from the graph planner."""

from __future__ import annotations

import ast
import json
import os
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any

from fractal_planner import plan


def _module(path: str, source_root: PurePosixPath) -> str:
    relative = PurePosixPath(path).relative_to(source_root)
    if relative.suffix != ".py":
        raise ValueError(f"Python apply requires .py files: {path}")
    parts = relative.parent.parts if relative.stem == "__init__" else relative.with_suffix("").parts
    if not parts:
        raise ValueError(f"Python apply requires a named module: {path}")
    return ".".join(parts)


def _offset(lines: list[bytes], line: int, column: int) -> int:
    return sum(map(len, lines[: line - 1])) + column


def _rewritten_source(
    source: str,
    path: str,
    known: dict[str, str],
    relocated: dict[str, str],
    package: str,
    moving: bool,
) -> tuple[bytes, set[tuple[str, str]]]:
    tree = ast.parse(source, filename=path)
    lines = [line.encode("utf-8") for line in source.splitlines(keepends=True)]
    replacements: list[tuple[int, int, bytes]] = []
    observed: set[tuple[str, str]] = set()
    for node in ast.walk(tree):
        changed = False
        if isinstance(node, ast.ImportFrom):
            if node.level:
                parts = package.split(".") if package else []
                if node.level > len(parts):
                    raise ValueError(f"relative import escapes package: {path}:{node.lineno}")
                module = ".".join(parts[: len(parts) - node.level + 1] + ([node.module] if node.module else []))
            else:
                module = node.module or ""
            for alias in node.names:
                member = f"{module}.{alias.name}" if module else alias.name
                if member in known:
                    observed.add((path, known[member]))
                    if member in relocated:
                        raise ValueError(
                            f"cannot rewrite imported submodule: {path}:{node.lineno}: {member}"
                        )
            if module in known:
                observed.add((path, known[module]))
                if module in relocated or (node.level and moving):
                    node.module = relocated.get(module, module)
                    node.level = 0
                    changed = True
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in known:
                    observed.add((path, known[alias.name]))
                    if alias.name in relocated:
                        old_name = alias.name
                        if "." in old_name and alias.asname is None:
                            raise ValueError(f"dotted import cannot preserve bindings: {path}:{node.lineno}")
                        alias.name = relocated[old_name]
                        if alias.asname is None:
                            alias.asname = old_name
                        changed = True
        elif isinstance(node, ast.Call):
            function = node.func
            if (isinstance(function, ast.Name) and function.id == "__import__") or (
                isinstance(function, ast.Attribute) and function.attr == "import_module"
            ):
                raise ValueError(f"dynamic import cannot be checked safely: {path}:{node.lineno}")
        if changed:
            segment = ast.get_source_segment(source, node)
            if segment is None or "#" in segment:
                raise ValueError(f"cannot preserve import comments: {path}:{node.lineno}")
            start = _offset(lines, node.lineno, node.col_offset)
            end = _offset(lines, node.end_lineno, node.end_col_offset)
            replacements.append((start, end, ast.unparse(node).encode("utf-8")))
    content = source.encode("utf-8")
    for start, end, replacement in sorted(replacements, reverse=True):
        content = content[:start] + replacement + content[end:]
    compile(content, path, "exec")
    return content, observed


def apply(data: dict[str, Any], root: Path, graph_path: Path) -> dict[str, Any]:
    """Apply only a fully checked Python graph; leave the source tree intact on preflight errors."""
    result = plan(data)
    if not result["moves"]:
        return {**result, "rewritten": []}
    root = root.resolve()
    if graph_path.is_symlink():
        raise ValueError("graph file must be a regular file inside the project")
    graph_path = graph_path.resolve()
    if not graph_path.is_relative_to(root) or not graph_path.is_file():
        raise ValueError("graph file must be a regular file inside the project")
    if json.loads(graph_path.read_text(encoding="utf-8")) != data:
        raise ValueError("graph file changed since it was read")
    roots = {entry["id"]: PurePosixPath(entry["path"]) for entry in data["roots"]}
    files = {entry["id"]: entry for entry in data["files"]}
    paths = {id: root / entry["path"] for id, entry in files.items()}
    destinations = {move["id"]: move["to"] for move in result["moves"]}
    known = {
        _module(entry["path"], roots[entry["root"]]): id for id, entry in files.items()
    }
    if len(known) != len(files):
        raise ValueError("Python modules are ambiguous across source roots")
    relocated = {
        _module(files[id]["path"], roots[files[id]["root"]]): _module(
            target, roots[files[id]["root"]]
        )
        for id, target in destinations.items()
    }
    indexed = {path for source_root in roots.values() for path in (root / source_root).rglob("*.py")}
    if indexed != set(paths.values()):
        raise ValueError("source roots have Python files missing from the graph")
    final_paths = {
        root / destinations.get(id, entry["path"]) for id, entry in files.items()
    }
    for target in final_paths:
        for parent in target.parents:
            if parent == root:
                break
            if parent.with_suffix(".py") in final_paths:
                raise ValueError(f"destination would shadow Python module: {parent}")
    for id, path in paths.items():
        if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root):
            raise ValueError(f"source file unavailable or unsafe: {files[id]['path']}")
    for id, target in destinations.items():
        path = root / target
        if (path.exists() and path not in paths.values()) or not path.parent.resolve().is_relative_to(root):
            raise ValueError(f"destination occupied or unsafe: {target}")
        if any(parent.exists() and not parent.is_dir() for parent in path.parents if parent != root):
            raise ValueError(f"destination directory occupied: {target}")

    expected: set[tuple[str, str]] = set()
    for edge in data["edges"]:
        source, target = edge["from"], edge["to"]
        if edge["kind"] != "import":
            raise ValueError(f"Python apply cannot rewrite {edge['kind']} references")
        if (source in destinations or target in destinations) and (
            not edge["resolved"] or not edge["rewriteable"]
        ):
            raise ValueError(f"reference cannot be rewritten: {source} -> {target}")
        if target is not None:
            expected.add((files[source]["path"], target))

    contents: dict[str, bytes] = {}
    observed: set[tuple[str, str]] = set()
    rewritten: list[str] = []
    for id, original in sorted(paths.items()):
        before = original.read_bytes()
        text = before.decode("utf-8")
        source_module = _module(files[id]["path"], roots[files[id]["root"]])
        package = source_module if original.name == "__init__.py" else source_module.rpartition(".")[0]
        after, imports = _rewritten_source(
            text, files[id]["path"], known, relocated, package, id in destinations
        )
        observed.update(imports)
        if after != before:
            rewritten.append(id)
        if after != before or id in destinations:
            contents[id] = after
    if observed != expected:
        missing = sorted(expected - observed)
        extra = sorted(observed - expected)
        raise ValueError(f"source/graph import mismatch: missing={missing}, extra={extra}")

    updated = json.loads(json.dumps(data))
    for entry in updated["files"]:
        entry["path"] = destinations.get(entry["id"], entry["path"])
    if plan(updated)["moves"]:
        raise ValueError("proposed layout is not stable after application")

    changes = {paths[id]: root / destinations.get(id, files[id]["path"]) for id in contents}
    if graph_path in set(paths.values()) | set(changes.values()):
        raise ValueError("graph file overlaps a source file")
    backups = {path: path.read_bytes() for path in changes}
    backups[graph_path] = graph_path.read_bytes()
    new_paths = set(changes.values()) - set(backups)
    created_dirs: list[Path] = []
    with tempfile.TemporaryDirectory(prefix=".fractal-apply-", dir=root) as temporary:
        staging = Path(temporary)
        payloads = {changes[paths[id]]: content for id, content in contents.items()}
        payloads[graph_path] = (json.dumps(updated, indent=2) + "\n").encode("utf-8")
        for index, (target, content) in enumerate(payloads.items()):
            (staging / str(index)).write_bytes(content)
        try:
            for index, target in enumerate(payloads):
                missing = []
                parent = target.parent
                while not parent.exists() and parent != root:
                    missing.append(parent)
                    parent = parent.parent
                for folder in reversed(missing):
                    folder.mkdir()
                    created_dirs.append(folder)
                os.replace(staging / str(index), target)
            for old_path in set(changes) - set(changes.values()):
                old_path.unlink()
        except OSError:
            for new_path in new_paths:
                new_path.unlink(missing_ok=True)
            for path, content in backups.items():
                path.write_bytes(content)
            for folder in reversed(created_dirs):
                folder.rmdir()
            raise
    return {**result, "rewritten": sorted(rewritten)}
