"""Preflight and apply TypeScript file moves using the project's compiler."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from fractal_planner import plan


def apply(data: dict[str, Any], root: Path, graph_path: Path) -> dict[str, Any]:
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
    if len(data["roots"]) != 1:
        raise ValueError("TypeScript apply supports exactly one source root")
    source_dir = root / data["roots"][0]["path"]
    files = {entry["id"]: entry for entry in data["files"]}
    paths = {id: root / entry["path"] for id, entry in files.items()}
    destinations = {move["id"]: move["to"] for move in result["moves"]}
    if any(path.suffix not in (".ts", ".tsx") for path in paths.values()):
        raise ValueError("TypeScript apply requires .ts or .tsx files")
    indexed = set(paths.values())
    discovered = {p for p in source_dir.rglob("*") if p.suffix in (".ts", ".tsx") and p.is_file()}
    if discovered != indexed:
        raise ValueError("source root has TypeScript files missing from the graph")
    if any(p.suffix in (".js", ".jsx", ".mjs", ".cjs") for p in source_dir.rglob("*") if p.is_file()):
        raise ValueError("JavaScript source files may reference moved TypeScript files")
    for id, path in paths.items():
        if any(parent.is_symlink() for parent in (path, *path.parents) if parent != root) or not path.is_file() or not path.resolve().is_relative_to(root):
            raise ValueError(f"source file unavailable or unsafe: {files[id]['path']}")
        try:
            path.read_bytes().decode("utf-8")
        except UnicodeDecodeError as error:
            raise ValueError(f"source file is not UTF-8: {files[id]['path']}") from error
    for target in destinations.values():
        path = root / target
        if any(parent.is_symlink() for parent in (path, *path.parents) if parent != root) or (path.exists() and path not in indexed) or not path.parent.resolve().is_relative_to(root):
            raise ValueError(f"destination occupied or unsafe: {target}")
        if any(parent.exists() and not parent.is_dir() for parent in path.parents if parent != root):
            raise ValueError(f"destination directory occupied: {target}")
    expected: set[tuple[str, str]] = set()
    for edge in data["edges"]:
        source, target = edge["from"], edge["to"]
        if edge["kind"] != "import":
            raise ValueError(f"TypeScript apply cannot rewrite {edge['kind']} references")
        if not edge["resolved"] or not edge["rewriteable"] or target is None:
            raise ValueError(f"reference cannot be checked: {source} -> {target}")
        expected.add((source, target))
    compiler_input = {
        "root": str(root),
        "files": [{"id": id, "path": entry["path"], "destination": destinations.get(id, entry["path"])}
                  for id, entry in files.items()],
    }
    try:
        process = subprocess.run(
            ["node", str(Path(__file__).with_suffix(".js"))],
            input=json.dumps(compiler_input), capture_output=True, text=True, check=False,
        )
    except OSError as error:
        raise ValueError(f"TypeScript compiler unavailable: {error}") from error
    if process.returncode:
        raise ValueError(f"TypeScript preflight failed: {process.stderr.strip()}")
    checked = json.loads(process.stdout)
    observed = {tuple(pair) for pair in checked["observed"]}
    if observed != expected:
        raise ValueError(f"source/graph import mismatch: missing={sorted(expected - observed)}, extra={sorted(observed - expected)}")
    contents: dict[str, bytes] = {}
    rewritten = []
    for id, path in paths.items():
        before = path.read_bytes()
        after = checked["output"][id].encode("utf-8")
        if after != before:
            rewritten.append(id)
        if after != before or id in destinations:
            contents[id] = after
    updated = json.loads(json.dumps(data))
    for entry in updated["files"]:
        entry["path"] = destinations.get(entry["id"], entry["path"])
    if plan(updated)["moves"]:
        raise ValueError("proposed layout is not stable after application")
    changes = {paths[id]: root / destinations.get(id, files[id]["path"]) for id in contents}
    if graph_path in indexed | set(changes.values()):
        raise ValueError("graph file overlaps a source file")
    backups = {path: path.read_bytes() for path in changes}
    backups[graph_path] = graph_path.read_bytes()
    new_paths = set(changes.values()) - set(backups)
    created_dirs: list[Path] = []
    with tempfile.TemporaryDirectory(prefix=".fractal-apply-", dir=root) as temporary:
        staging = Path(temporary)
        payloads = {changes[paths[id]]: content for id, content in contents.items()}
        payloads[graph_path] = (json.dumps(updated, indent=2) + "\n").encode("utf-8")
        for index, content in enumerate(payloads.values()):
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
