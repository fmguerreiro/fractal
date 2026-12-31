"""Turn scanned references and a placement policy into a planner graph."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path, PurePosixPath
from typing import Any

from fractal.language import Discovery, Language


def within(path: str, prefix: str) -> bool:
    return path == prefix or prefix == "." or path.startswith(prefix + "/")


def policy_path(value: Any) -> str:
    if not isinstance(value, str) or not value or "\\" in value:
        raise ValueError("scan policy paths must be normalized and checkout-relative")
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or str(path) != value:
        raise ValueError(f"scan policy path must be normalized and checkout-relative: {value}")
    return value


def _paths(value: Any, name: str) -> list[str]:
    if not isinstance(value, list):
        raise ValueError(f"scan policy {name} must be an array of paths")
    return [policy_path(path) for path in value]


def load_policy(path: Path | None) -> dict:
    if path is None:
        return {}
    with path.open(encoding="utf-8") as source:
        value = json.load(source)
    if not isinstance(value, dict) or value.keys() - {"features", "movable", "fixed", "sharedHomes"}:
        raise ValueError("scan policy must contain only features, movable, fixed, or sharedHomes")
    return value


def build(discovery: Discovery, policy: dict[str, Any], language: Language,
          infer_features: bool) -> tuple[dict[str, Any], dict[str, Any] | None]:
    roots_by_file = discovery.roots_by_file

    def mapping(name: str) -> dict:
        value = policy.get(name, {})
        if not isinstance(value, dict):
            raise ValueError(f"scan policy {name} must be an object")
        return value

    roles = {file: language.classify(PurePosixPath(file))
             for path in roots_by_file for file in discovery.members.get(path, (path,))}
    references: dict[tuple[str, str], tuple[bool, bool]] = {}
    for edge in discovery.edges:
        pair = edge["from"], edge["to"]
        rewriteable, owned = references.get(pair, (True, False))
        role = roles[edge.get("source", edge["from"])]
        references[pair] = (rewriteable and edge["rewriteable"],
                            owned or (role.owns and edge.get("ownership", True)))
    edges = []
    owners: Counter[str] = Counter()
    for (source, target), (rewriteable, ownership) in sorted(references.items()):
        edges.append({"from": source, "to": target, "kind": "import", "resolved": True,
                      "rewriteable": rewriteable, "ownership": ownership})
        if ownership:
            owners[target] += 1
    inference = None
    if infer_features and language.infer is not None:
        policy, inference = language.infer(next(iter(roots_by_file.values())), edges)
    roots: dict[str, dict[str, Any]] = {
        path: {"id": path, "path": path} for path in sorted(set(roots_by_file.values()))
    }
    for path, features in mapping("features").items():
        if path not in roots:
            raise ValueError(f"unknown scan policy root: {path}")
        roots[path]["features"] = _paths(features, "features")
    movable = _paths(policy.get("movable", []), "movable")
    fixed = _paths(policy.get("fixed", []), "fixed")
    shared_homes = {policy_path(file): policy_path(home) for file, home in mapping("sharedHomes").items()}
    if missing := shared_homes.keys() - roots_by_file.keys():
        raise ValueError("unknown shared-home files: " + ", ".join(sorted(missing)))
    files = []
    for file, root in sorted(roots_by_file.items()):
        members = discovery.members.get(file, (file,))
        eligible = file not in discovery.fixed and all(roles[path].eligible for path in members)
        opted_in = (file in shared_homes or any(within(file, p) for p in roots[root].get("features", []))
                    or all(any(within(path, p) for p in movable) for path in members))
        entry: dict[str, Any] = {"id": file, "path": file, "root": root, "placement": "fixed"}
        if discovery.members:
            entry["members"] = members
        if eligible and opted_in and not any(within(path, p) for path in members for p in fixed):
            entry["placement"] = "shareable" if owners[file] > 1 or file in shared_homes else "private"
            if file in shared_homes:
                entry["sharedHome"] = shared_homes[file]
        elif file in shared_homes:
            raise ValueError(f"shared-home file is fixed: {file}")
        files.append(entry)
    graph: dict[str, Any] = {
        "schemaVersion": 1, "caseSensitive": sys.platform not in {"darwin", "win32"},
        "previewOnly": True, "roots": list(roots.values()), "files": files, "edges": edges,
    }
    if discovery.members:
        graph["unit"] = "package"
    return graph, inference
