"""Read and validate the dependency graph that placement works on."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any


@dataclass(frozen=True)
class File:
    id: str
    path: PurePosixPath
    root: str
    placement: str
    shared_home: PurePosixPath | None


@dataclass(frozen=True)
class Edge:
    consumer: str
    dependency: str | None
    kind: str
    resolved: bool
    rewriteable: bool
    ownership: bool


@dataclass(frozen=True)
class Graph:
    case_sensitive: bool
    roots: dict[str, PurePosixPath]
    features: dict[str, list[PurePosixPath]]  # Only roots that opted into feature placement.
    files: dict[str, File]
    edges: list[Edge]
    packages: bool


def _object(value: Any, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be an object")
    return value


def _items(value: Any, name: str) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise ValueError(f"{name} must be an array")
    return [_object(item, f"{name}[{i}]") for i, item in enumerate(value)]


def _string(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{name} must be a nonempty string")
    return value


def _path(value: Any, name: str) -> PurePosixPath:
    text = _string(value, name)
    if (
        text.startswith("/")
        or "\\" in text
        or any(part in ("", ".", "..") for part in text.split("/"))
    ):
        raise ValueError(f"{name} must be a normalized, relative POSIX path")
    return PurePosixPath(text)


def _key(path: PurePosixPath, case_sensitive: bool) -> tuple[str, ...]:
    parts = path.parts
    return parts if case_sensitive else tuple(part.casefold() for part in parts)


def within(path: PurePosixPath, root: PurePosixPath, case_sensitive: bool) -> bool:
    return _key(path, case_sensitive)[: len(root.parts)] == _key(root, case_sensitive)


def feature_at(
    directory: PurePosixPath, features: list[PurePosixPath], case_sensitive: bool
) -> PurePosixPath | None:
    return next((feature for feature in features if within(directory, feature, case_sensitive)), None)


def find_conflicts(paths: dict[str, PurePosixPath], case_sensitive: bool, packages: bool = False) -> set[str]:
    """Detect duplicate destinations and files used as directories."""
    owners: dict[tuple[str, ...], str] = {}
    conflicts: set[str] = set()
    for id in sorted(paths):
        key = _key(paths[id], case_sensitive)
        if key in owners:
            conflicts.update((owners[key], id))
        else:
            owners[key] = id
    if packages:
        return conflicts
    for id, path in paths.items():
        key = _key(path, case_sensitive)
        for length in range(1, len(key)):
            if key[:length] in owners:
                conflicts.update((owners[key[:length]], id))
    module_dirs = {
        path.with_suffix("").parts: id
        for id, path in paths.items()
        if path.suffix == ".py"
    }
    for id, path in paths.items():
        for parent in path.parents:
            owner = module_dirs.get(parent.parts)
            if owner is not None and owner != id:
                conflicts.update((owner, id))
    return conflicts


def _parse_features(declared: Any, id: str, root: PurePosixPath, case_sensitive: bool) -> list[PurePosixPath]:
    if not isinstance(declared, list) or not declared:
        raise ValueError(f"root {id} features must be a nonempty array")
    features: list[PurePosixPath] = []
    for value in declared:
        feature = _path(value, f"root {id} feature")
        if len(feature.parts) <= len(root.parts) or not within(feature, root, case_sensitive):
            raise ValueError(f"feature {feature} must lie strictly within root {id}")
        if any(
            within(feature, other, case_sensitive) or within(other, feature, case_sensitive)
            for other in features
        ):
            raise ValueError(f"features overlap in root {id}: {feature}")
        features.append(feature)
    return features


def _parse_roots(
    value: Any, case_sensitive: bool
) -> tuple[dict[str, PurePosixPath], dict[str, list[PurePosixPath]]]:
    roots: dict[str, PurePosixPath] = {}
    features: dict[str, list[PurePosixPath]] = {}
    for item in _items(value, "roots"):
        id = _string(item.get("id"), "root id")
        if id in roots:
            raise ValueError(f"duplicate root id: {id}")
        raw_path = item.get("path")
        roots[id] = PurePosixPath(".") if raw_path == "." else _path(raw_path, f"root {id} path")
        if "features" in item:
            features[id] = _parse_features(item["features"], id, roots[id], case_sensitive)
    if not roots:
        raise ValueError("at least one root is required")
    for id, path in roots.items():
        for other, other_path in roots.items():
            if id != other and within(path, other_path, case_sensitive):
                raise ValueError(f"roots overlap: {id}, {other}")
    return roots, features


def _parse_files(
    value: Any,
    roots: dict[str, PurePosixPath],
    features: dict[str, list[PurePosixPath]],
    case_sensitive: bool,
    packages: bool,
) -> dict[str, File]:
    files: dict[str, File] = {}
    paths: set[tuple[str, ...]] = set()
    for item in _items(value, "files"):
        id = _string(item.get("id"), "file id")
        if id in files:
            raise ValueError(f"duplicate file id: {id}")
        raw_path = item.get("path")
        path = PurePosixPath(".") if packages and raw_path == "." else _path(raw_path, f"file {id} path")
        key = _key(path, case_sensitive)
        if key in paths:
            raise ValueError(f"duplicate file path: {path}")
        paths.add(key)
        root = _string(item.get("root"), f"file {id} root")
        if root not in roots or not within(path, roots[root], case_sensitive):
            raise ValueError(f"file {id} must lie within its declared root")
        placement = item.get("placement")
        if placement not in ("fixed", "private", "shareable"):
            raise ValueError(f"file {id} placement must be fixed, private, or shareable")
        shared_home = None
        if "sharedHome" in item:
            shared_home = _path(item["sharedHome"], f"file {id} sharedHome")
            if placement != "shareable" or root not in features:
                raise ValueError(f"file {id} sharedHome requires shareable placement and a root with features")
            if not within(shared_home, roots[root], case_sensitive):
                raise ValueError(f"file {id} sharedHome must lie within its root")
            if feature_at(shared_home, features[root], case_sensitive) is not None:
                raise ValueError(f"file {id} sharedHome must lie outside feature directories")
        files[id] = File(id, path, root, placement, shared_home)
    if not packages and find_conflicts({id: file.path for id, file in files.items()}, case_sensitive):
        raise ValueError("input has a file occupying another file's directory")
    return files


def _parse_edges(value: Any, files: dict[str, File]) -> list[Edge]:
    edges: list[Edge] = []
    for item in _items(value, "edges"):
        source = _string(item.get("from"), "edge from")
        target = item.get("to")
        if source not in files or (target is not None and target not in files):
            raise ValueError(f"edge has unknown file id: {source} -> {target}")
        kind = _string(item.get("kind"), "edge kind")
        if kind not in ("import", "resource", "build", "runtime"):
            raise ValueError("edge kind must be import, resource, build, or runtime")
        resolved, rewriteable = item.get("resolved"), item.get("rewriteable")
        if type(resolved) is not bool or type(rewriteable) is not bool:
            raise ValueError("edge resolved and rewriteable must be booleans")
        ownership = item.get("ownership", True)
        if type(ownership) is not bool:
            raise ValueError("edge ownership must be a boolean")
        if resolved and target is None:
            raise ValueError("resolved edge must name a dependency")
        edges.append(Edge(source, target, kind, resolved, rewriteable, ownership))
    return edges


def parse(data: Any) -> Graph:
    graph = _object(data, "graph")
    if type(graph.get("schemaVersion")) is not int or graph["schemaVersion"] != 1:
        raise ValueError("schemaVersion must be 1")
    case_sensitive = graph.get("caseSensitive")
    if type(case_sensitive) is not bool:
        raise ValueError("caseSensitive must be a boolean")
    roots, features = _parse_roots(graph.get("roots"), case_sensitive)
    packages = graph.get("unit") == "package"
    if packages and graph.get("previewOnly") is not True:
        raise ValueError("package graphs are preview only")
    files = _parse_files(graph.get("files"), roots, features, case_sensitive, packages)
    return Graph(case_sensitive, roots, features, files, _parse_edges(graph.get("edges"), files), packages)
