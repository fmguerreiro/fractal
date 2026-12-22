"""Shared checks and all-or-nothing writes for moving Python and TypeScript files."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fractal.placement import plan


@dataclass(frozen=True)
class SourceMoves:
    data: dict[str, Any]
    root: Path
    graph_path: Path
    files: dict[str, dict[str, Any]]
    paths: dict[str, Path]
    destinations: dict[str, str]


def prepare(data: dict[str, Any], moves: list[dict[str, str]], root: Path, graph_path: Path) -> SourceMoves:
    root = root.resolve()
    if graph_path.is_symlink():
        raise ValueError("graph file must be a regular file inside the project")
    graph_path = graph_path.resolve()
    if not graph_path.is_relative_to(root) or not graph_path.is_file():
        raise ValueError("graph file must be a regular file inside the project")
    if json.loads(graph_path.read_text(encoding="utf-8")) != data:
        raise ValueError("graph file changed since it was read")
    files = {entry["id"]: entry for entry in data["files"]}
    return SourceMoves(
        data, root, graph_path, files,
        paths={id: root / entry["path"] for id, entry in files.items()},
        destinations={move["id"]: move["to"] for move in moves},
    )


def write(moves: SourceMoves, contents: dict[str, bytes]) -> None:
    """Write new contents by file ID, delete moved originals, and update the graph file."""
    root, graph_path, paths = moves.root, moves.graph_path, moves.paths
    updated = json.loads(json.dumps(moves.data))
    for entry in updated["files"]:
        entry["path"] = moves.destinations.get(entry["id"], entry["path"])
    if plan(updated)["moves"]:
        raise ValueError("proposed layout is not stable after application")

    changes = {paths[id]: root / moves.destinations.get(id, moves.files[id]["path"]) for id in contents}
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
