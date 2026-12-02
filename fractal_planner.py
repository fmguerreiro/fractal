"""Plan a fractal file layout from an explicitly owned dependency graph."""

from __future__ import annotations

import argparse
import heapq
import json
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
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


def _within(path: PurePosixPath, root: PurePosixPath, case_sensitive: bool) -> bool:
    return _key(path, case_sensitive)[: len(root.parts)] == _key(root, case_sensitive)


def _common_parent(paths: list[PurePosixPath], case_sensitive: bool) -> PurePosixPath:
    parts = list(paths[0].parts)
    for path in paths[1:]:
        other = path.parts
        count = 0
        while count < min(len(parts), len(other)):
            left, right = parts[count], other[count]
            if (left if case_sensitive else left.casefold()) != (
                right if case_sensitive else right.casefold()
            ):
                break
            count += 1
        parts = parts[:count]
    return PurePosixPath(*parts)


def _feature_at(
    directory: PurePosixPath, features: list[PurePosixPath], case_sensitive: bool
) -> PurePosixPath | None:
    return next((feature for feature in features if _within(directory, feature, case_sensitive)), None)


def _private_directory(consumer: PurePosixPath) -> PurePosixPath:
    stem = consumer.name.rsplit(".", 1)[0]
    return consumer.parent if stem == "__init__" else consumer.parent / (stem[:1].lower() + stem[1:])


def _feature_placement(
    file: File,
    users: list[PurePosixPath],
    features: list[PurePosixPath],
    case_sensitive: bool,
) -> tuple[PurePosixPath | None, str]:
    owners = {_feature_at(user.parent, features, case_sensitive) for user in users}
    if None in owners:
        return None, "consumer outside declared features"
    if len(owners) > 1:
        if file.placement != "shareable":
            return None, "private file has consumers in multiple features"
        if file.shared_home is None:
            return None, "no declared shared home"
        return file.shared_home, "shared across features"
    if _feature_at(file.path.parent, features, case_sensitive) not in owners:
        return None, "file and consumers are not in the same feature"
    if len(users) == 1:
        return _private_directory(users[0]), "sole consumer in feature"
    return _common_parent([user.parent for user in users], case_sensitive), "shared within feature"


def _cycles(files: dict[str, File], edges: list[Edge]) -> set[str]:
    """Iterative Kosaraju: pin exactly cyclic members, not their dependencies."""
    outgoing = {id: set() for id in files}
    incoming = {id: set() for id in files}
    for edge in edges:
        if edge.ownership and edge.resolved and edge.dependency is not None:
            outgoing[edge.consumer].add(edge.dependency)
            incoming[edge.dependency].add(edge.consumer)

    seen: set[str] = set()
    finish: list[str] = []
    for start in sorted(files):
        if start in seen:
            continue
        seen.add(start)
        stack = [(start, iter(sorted(outgoing[start])))]
        while stack:
            node, neighbors = stack[-1]
            neighbor = next(neighbors, None)
            if neighbor is None:
                finish.append(node)
                stack.pop()
            elif neighbor not in seen:
                seen.add(neighbor)
                stack.append((neighbor, iter(sorted(outgoing[neighbor]))))

    seen.clear()
    cyclic: set[str] = set()
    for start in reversed(finish):
        if start in seen:
            continue
        component = set()
        stack = [start]
        seen.add(start)
        while stack:
            node = stack.pop()
            component.add(node)
            for neighbor in sorted(incoming[node]):
                if neighbor not in seen:
                    seen.add(neighbor)
                    stack.append(neighbor)
        if len(component) > 1 or start in outgoing[start]:
            cyclic.update(component)
    return cyclic


def _ordered(files: dict[str, File], edges: list[Edge], pinned: set[str]) -> list[str]:
    outgoing = {id: set() for id in files}
    indegree = {id: 0 for id in files}
    for edge in edges:
        target = edge.dependency
        if not edge.ownership or not edge.resolved or target is None or (edge.consumer in pinned and target in pinned):
            continue
        if target not in outgoing[edge.consumer]:
            outgoing[edge.consumer].add(target)
            indegree[target] += 1
    ready = [id for id, degree in indegree.items() if degree == 0]
    heapq.heapify(ready)
    order = []
    while ready:
        id = heapq.heappop(ready)
        order.append(id)
        for target in sorted(outgoing[id]):
            indegree[target] -= 1
            if indegree[target] == 0:
                heapq.heappush(ready, target)
    if len(order) != len(files):
        raise ValueError("dependency cycle remains after pinning")
    return order


def _conflicts(paths: dict[str, PurePosixPath], case_sensitive: bool) -> set[str]:
    """Detect duplicate destinations and files used as directories."""
    owners: dict[tuple[str, ...], str] = {}
    conflicts: set[str] = set()
    for id in sorted(paths):
        key = _key(paths[id], case_sensitive)
        if key in owners:
            conflicts.update((owners[key], id))
        else:
            owners[key] = id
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


def plan(data: Any) -> dict[str, Any]:
    graph = _object(data, "graph")
    if type(graph.get("schemaVersion")) is not int or graph["schemaVersion"] != 1:
        raise ValueError("schemaVersion must be 1")
    case_sensitive = graph.get("caseSensitive")
    if type(case_sensitive) is not bool:
        raise ValueError("caseSensitive must be a boolean")

    roots: dict[str, PurePosixPath] = {}
    features_by_root: dict[str, list[PurePosixPath]] = {}
    for item in _items(graph.get("roots"), "roots"):
        id = _string(item.get("id"), "root id")
        if id in roots:
            raise ValueError(f"duplicate root id: {id}")
        raw_path = item.get("path")
        roots[id] = PurePosixPath(".") if raw_path == "." else _path(raw_path, f"root {id} path")
        if "features" in item:
            declared = item["features"]
            if not isinstance(declared, list) or not declared:
                raise ValueError(f"root {id} features must be a nonempty array")
            features: list[PurePosixPath] = []
            for value in declared:
                feature = _path(value, f"root {id} feature")
                if len(feature.parts) <= len(roots[id].parts) or not _within(feature, roots[id], case_sensitive):
                    raise ValueError(f"feature {feature} must lie strictly within root {id}")
                if any(
                    _within(feature, other, case_sensitive) or _within(other, feature, case_sensitive)
                    for other in features
                ):
                    raise ValueError(f"features overlap in root {id}: {feature}")
                features.append(feature)
            features_by_root[id] = features
    if not roots:
        raise ValueError("at least one root is required")
    for id, path in roots.items():
        for other, other_path in roots.items():
            if id != other and _within(path, other_path, case_sensitive):
                raise ValueError(f"roots overlap: {id}, {other}")

    files: dict[str, File] = {}
    original_paths: set[tuple[str, ...]] = set()
    for item in _items(graph.get("files"), "files"):
        id = _string(item.get("id"), "file id")
        if id in files:
            raise ValueError(f"duplicate file id: {id}")
        path = _path(item.get("path"), f"file {id} path")
        key = _key(path, case_sensitive)
        if key in original_paths:
            raise ValueError(f"duplicate file path: {path}")
        original_paths.add(key)
        root = _string(item.get("root"), f"file {id} root")
        if root not in roots or not _within(path, roots[root], case_sensitive):
            raise ValueError(f"file {id} must lie within its declared root")
        placement = item.get("placement")
        if placement not in ("fixed", "private", "shareable"):
            raise ValueError(f"file {id} placement must be fixed, private, or shareable")
        shared_home = None
        if "sharedHome" in item:
            shared_home = _path(item["sharedHome"], f"file {id} sharedHome")
            if placement != "shareable" or root not in features_by_root:
                raise ValueError(f"file {id} sharedHome requires shareable placement and a root with features")
            if not _within(shared_home, roots[root], case_sensitive):
                raise ValueError(f"file {id} sharedHome must lie within its root")
            if _feature_at(shared_home, features_by_root[root], case_sensitive) is not None:
                raise ValueError(f"file {id} sharedHome must lie outside feature directories")
        files[id] = File(id, path, root, placement, shared_home)
    initial = {id: file.path for id, file in files.items()}
    if _conflicts(initial, case_sensitive):
        raise ValueError("input has a file occupying another file's directory")

    edges: list[Edge] = []
    consumers = {id: set() for id in files}
    reasons: dict[str, str] = {
        id: "fixed by policy" for id, file in files.items() if file.placement == "fixed"
    }
    unknown_target = False
    for item in _items(graph.get("edges"), "edges"):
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
        if target is None:
            unknown_target = True
            reasons[source] = "unresolved reference"
        else:
            if ownership:
                consumers[target].add(source)
            if not resolved:
                reasons[source] = "unresolved reference"
                reasons[target] = "unresolved reference"
            elif not rewriteable:
                reasons[source] = "reference cannot be rewritten"
                reasons[target] = "reference cannot be rewritten"
            elif ownership and files[source].root != files[target].root:
                reasons[target] = "consumers cross root boundaries"

    if unknown_target:
        for id in files:
            reasons[id] = "unknown dependency target; cannot safely move files"
    for id in _cycles(files, edges):
        reasons[id] = "dependency cycle"
    for id, file in files.items():
        if id in reasons:
            continue
        users = consumers[id]
        if not users:
            reasons[id] = "no known consumer"
        elif file.root not in features_by_root and file.placement == "private" and len(users) != 1:
            reasons[id] = "private file has multiple consumers"
        elif file.root not in features_by_root and file.placement == "shareable" and len(users) < 2:
            reasons[id] = "shareable file needs multiple consumers"
        elif any(files[user].root != file.root for user in users):
            reasons[id] = "consumers cross root boundaries"

    while True:
        pinned = set(reasons)
        order = _ordered(files, edges, pinned)
        destinations: dict[str, PurePosixPath] = {}
        move_reasons: dict[str, str] = {}
        placement_reasons: dict[str, str] = {}
        for id in order:
            file = files[id]
            if id in pinned:
                destinations[id] = file.path
                continue
            users = [destinations[user] for user in sorted(consumers[id])]
            if file.root in features_by_root:
                directory, reason = _feature_placement(file, users, features_by_root[file.root], case_sensitive)
                if directory is None:
                    placement_reasons[id] = reason
                    destinations[id] = file.path
                    continue
            elif file.placement == "private":
                directory, reason = _private_directory(users[0]), "sole consumer"
            else:
                directory = _common_parent([user.parent for user in users], case_sensitive) / "shared"
                reason = "shared consumers"
            destination = directory / file.path.name
            if not _within(destination, roots[file.root], case_sensitive):
                placement_reasons[id] = "destination escapes root"
                destinations[id] = file.path
            else:
                destinations[id] = destination
                move_reasons[id] = reason
        conflicts = _conflicts(destinations, case_sensitive)
        new_pins = {id for id in conflicts if destinations[id] != initial[id]}
        if not new_pins:
            reasons.update(placement_reasons)
            break
        for id in new_pins:
            reasons[id] = "destination collision"

    return {
        "moves": [
            {
                "id": id,
                "from": str(files[id].path),
                "to": str(destinations[id]),
                "reason": move_reasons[id],
            }
            for id in sorted(files)
            if destinations[id] != files[id].path
        ],
        "pinned": [
            {"id": id, "reason": reasons[id]}
            for id in sorted(reasons)
        ],
    }


def main(argv: list[str] | None = None) -> int:
    args_list = sys.argv[1:] if argv is None else argv
    if args_list[:1] == ["scan"]:
        from dependency_scan import main as scan

        return scan(args_list[1:])
    if args_list[:1] == ["check-commit"]:
        from commit_advice import main as check_commit

        return check_commit(args_list[1:])
    parser = argparse.ArgumentParser(
        description="Plan file or Terraform module placement, or apply checked moves."
    )
    parser.add_argument("graph", help="Graph JSON path, -, or Terraform directory. See 'scan --help'.")
    parser.add_argument("--apply", action="store_true", help="Write checked moves and reference updates")
    parser.add_argument("--terraform", action="store_true", help="Scan Terraform modules instead of loading a graph")
    parser.add_argument("--allow-move", action="append", default=[], metavar="MODULE",
                        help="Mark a checkout-relative Terraform module private; repeat for more modules")
    args = parser.parse_args(args_list)
    try:
        if args.terraform:
            from terraform_adapter import run

            result = run(Path.cwd(), Path(args.graph), args.allow_move, args.apply)
            print(json.dumps(result, indent=2))
            return 0
        if args.allow_move:
            raise ValueError("--allow-move requires --terraform")
        if args.graph == "-":
            if args.apply:
                raise ValueError("--apply requires a graph file, not standard input")
            data = json.load(sys.stdin)
        else:
            with open(args.graph, encoding="utf-8") as source:
                data = json.load(source)
        if args.apply:
            if isinstance(data, dict) and data.get("previewOnly"):
                raise ValueError("scanned graphs are preview only; supply a checked graph to apply moves")
            extensions = {PurePosixPath(entry["path"]).suffix for entry in data["files"]}
            if extensions == {".py"}:
                from python_apply import apply
            elif extensions <= {".ts", ".tsx"} and extensions:
                from typescript_apply import apply
            else:
                raise ValueError("--apply requires exclusively Python or TypeScript files")
            result = apply(data, Path.cwd(), Path(args.graph))
        else:
            result = plan(data)
        print(json.dumps(result, indent=2))
    except (ValueError, OSError, SyntaxError) as error:
        print(f"fractal-planner: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
