"""Plan a fractal file layout from an explicitly owned dependency graph."""

from __future__ import annotations

import heapq
from pathlib import PurePosixPath
from typing import Any

from fractal.graph import Edge, File, Graph, feature_at, find_conflicts, parse, within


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


def private_directory(consumer: PurePosixPath) -> PurePosixPath:
    from fractal.language import default_private_directory
    from fractal.registry import for_extension

    language = for_extension(consumer.suffix)
    return (language.private_directory if language else default_private_directory)(consumer)


def _feature_placement(
    graph: Graph,
    file: File,
    users: list[PurePosixPath],
) -> tuple[PurePosixPath | None, str]:
    features = graph.features[file.root]
    directories = users if graph.packages else [user.parent for user in users]
    owners = {feature_at(directory, features, graph.case_sensitive) for directory in directories}
    if None in owners:
        return None, "consumer outside declared features"
    if len(owners) > 1:
        if file.placement != "shareable":
            return None, "private file has consumers in multiple features"
        if file.shared_home is None:
            return None, "no declared shared home"
        return file.shared_home, "shared across features"
    home = file.path if graph.packages else file.path.parent
    if feature_at(home, features, graph.case_sensitive) not in owners:
        return None, "file and consumers are not in the same feature"
    if len(users) == 1:
        return users[0] if graph.packages else private_directory(users[0]), "sole consumer in feature"
    return _common_parent(directories, graph.case_sensitive), "shared within feature"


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


def _pin_reasons(graph: Graph, consumers: dict[str, set[str]]) -> dict[str, str]:
    """Explain every file that must stay put whatever its destination would be."""
    files = graph.files
    reasons = {id: "fixed by policy" for id, file in files.items() if file.placement == "fixed"}
    for edge in graph.edges:
        source, target = edge.consumer, edge.dependency
        if target is None:
            reasons[source] = "unresolved reference"
        elif not edge.resolved:
            reasons[source] = reasons[target] = "unresolved reference"
        elif not edge.rewriteable:
            reasons[source] = reasons[target] = "reference cannot be rewritten"
        elif edge.ownership and files[source].root != files[target].root:
            reasons[target] = "consumers cross root boundaries"
    if any(edge.dependency is None for edge in graph.edges):
        reasons.update(dict.fromkeys(files, "unknown dependency target; cannot safely move files"))
    reasons.update(dict.fromkeys(_cycles(files, graph.edges), "dependency cycle"))
    for id, file in files.items():
        if id in reasons:
            continue
        users = consumers[id]
        if not users:
            reasons[id] = "no known consumer"
        elif file.root not in graph.features and file.placement == "private" and len(users) != 1:
            reasons[id] = "private file has multiple consumers"
        elif file.root not in graph.features and file.placement == "shareable" and len(users) < 2:
            reasons[id] = "shareable file needs multiple consumers"
        elif any(files[user].root != file.root for user in users):
            reasons[id] = "consumers cross root boundaries"
    return reasons


def _destination(graph: Graph, file: File, users: list[PurePosixPath]) -> tuple[PurePosixPath | None, str]:
    if file.root in graph.features:
        directory, reason = _feature_placement(graph, file, users)
        if directory is None:
            return None, reason
    elif file.placement == "private":
        directory = users[0] if graph.packages else private_directory(users[0])
        reason = "sole consumer"
    else:
        directories = users if graph.packages else [user.parent for user in users]
        directory = _common_parent(directories, graph.case_sensitive) / "shared"
        reason = "shared consumers"
    destination = directory / file.path.name
    if graph.packages and within(directory, file.path, graph.case_sensitive):
        return None, "destination inside package"
    if not within(destination, graph.roots[file.root], graph.case_sensitive):
        return None, "destination escapes root"
    return destination, reason


def plan(data: Any) -> dict[str, Any]:
    graph = parse(data)
    files = graph.files
    consumers: dict[str, set[str]] = {id: set() for id in files}
    for edge in graph.edges:
        if edge.ownership and edge.dependency is not None:
            consumers[edge.dependency].add(edge.consumer)
    reasons = _pin_reasons(graph, consumers)

    while True:
        destinations: dict[str, PurePosixPath] = {}
        move_reasons: dict[str, str] = {}
        stay_reasons: dict[str, str] = {}
        for id in _ordered(files, graph.edges, set(reasons)):
            destinations[id] = files[id].path
            if id in reasons:
                continue
            users = [destinations[user] for user in sorted(consumers[id])]
            destination, reason = _destination(graph, files[id], users)
            if destination is None:
                stay_reasons[id] = reason
            else:
                destinations[id] = destination
                move_reasons[id] = reason
        collisions = {id for id in find_conflicts(destinations, graph.case_sensitive, graph.packages)
                      if destinations[id] != files[id].path}
        if not collisions:
            break
        # Pinning a file changes where its dependencies belong, so place everything again.
        reasons.update(dict.fromkeys(collisions, "destination collision"))
    reasons.update(stay_reasons)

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
        "pinned": [{"id": id, "reason": reasons[id]} for id in sorted(reasons)],
    }
