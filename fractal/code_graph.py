"""Turn scanned references and a placement policy into a planner graph."""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from pathlib import Path, PurePosixPath
from typing import Any

from fractal.typescript.feature_inference import infer

_NON_OWNER_DIRS = {"test", "tests", "__tests__", "stories", ".storybook", "e2e", "scripts"}
_TEST_NAMES = re.compile(r"(?:^test_|_test\.py$|^conftest\.py$|\.(?:test|spec|stories)\.)")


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


def _owns(file: str) -> bool:
    parts = PurePosixPath(file).parts
    return not (_NON_OWNER_DIRS.intersection(parts[:-1]) or _TEST_NAMES.search(parts[-1]))


def build(roots_by_file: dict[str, str], raw_edges: list[dict], policy: dict,
          infer_features: bool) -> tuple[dict, dict | None]:
    def mapping(name: str) -> dict:
        value = policy.get(name, {})
        if not isinstance(value, dict):
            raise ValueError(f"scan policy {name} must be an object")
        return value

    references: dict[tuple[str, str], bool] = {}
    for edge in raw_edges:
        pair = edge["from"], edge["to"]
        references[pair] = references.get(pair, True) and edge["rewriteable"]
    edges = []
    owners: Counter[str] = Counter()
    for (source, target), rewriteable in sorted(references.items()):
        ownership = _owns(source)
        edges.append({"from": source, "to": target, "kind": "import", "resolved": True,
                      "rewriteable": rewriteable, "ownership": ownership})
        if ownership:
            owners[target] += 1
    inference = None
    if infer_features:
        policy, inference = infer(next(iter(roots_by_file.values())), edges)
    roots = {path: {"id": path, "path": path} for path in sorted(set(roots_by_file.values()))}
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
        path = PurePosixPath(file)
        eligible = (path.suffix in {".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"} and not file.endswith(".d.ts")
                    and path.name not in {"__init__.py", "__main__.py"} and _owns(file))
        opted_in = (file in shared_homes or any(within(file, p) for p in movable)
                    or any(within(file, p) for p in roots[root].get("features", [])))
        entry = {"id": file, "path": file, "root": root, "placement": "fixed"}
        if eligible and opted_in and not any(within(file, p) for p in fixed):
            entry["placement"] = "shareable" if owners[file] > 1 or file in shared_homes else "private"
            if file in shared_homes:
                entry["sharedHome"] = shared_homes[file]
        elif file in shared_homes:
            raise ValueError(f"shared-home file is fixed: {file}")
        files.append(entry)
    graph = {"schemaVersion": 1, "caseSensitive": sys.platform not in {"darwin", "win32"},
             "previewOnly": True, "roots": list(roots.values()), "files": files, "edges": edges}
    return graph, inference
