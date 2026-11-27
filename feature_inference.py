from __future__ import annotations

from collections import defaultdict
from pathlib import PurePosixPath

_ROUTE_NAMES = {"page", "layout", "not-found"}
_ROUTE_EXTENSIONS = {".ts", ".tsx", ".js", ".jsx"}
_SCREEN_EXTENSIONS = {".tsx", ".jsx"}


def _local_dependencies(screen: PurePosixPath, imports: dict[PurePosixPath, set[PurePosixPath]]) -> set[PurePosixPath]:
    folder = screen.parent
    seen = {screen}
    pending = [screen]
    while pending:
        for target in imports.get(pending.pop(), ()):
            if target not in seen and target.is_relative_to(folder):
                seen.add(target)
                pending.append(target)
    seen.remove(screen)
    return seen


def infer(root: str, edges: list[dict]) -> tuple[dict, dict]:
    """Suggest a preview policy from Next.js route imports and explain its choices."""
    scope = PurePosixPath(root)
    routers = (scope / "app", scope / "src/app")

    def in_router(file: PurePosixPath) -> bool:
        return any(file.is_relative_to(router) for router in routers)

    def is_route(file: PurePosixPath) -> bool:
        return file.stem in _ROUTE_NAMES and file.suffix in _ROUTE_EXTENSIONS and in_router(file)

    imports = defaultdict(set)
    for edge in edges:
        if edge["ownership"]:
            imports[PurePosixPath(edge["from"])].add(PurePosixPath(edge["to"]))

    entries = defaultdict(set)
    for source, targets in imports.items():
        for target in targets:
            for folder in target.parents:
                if source.is_relative_to(folder):
                    break
                entries[folder].add((source, target))

    def is_external_component(file: PurePosixPath) -> bool:
        return file.suffix in _SCREEN_EXTENSIONS and not in_router(file)

    locality = {}

    def local_score(screen: PurePosixPath) -> int:
        if screen not in locality:
            local = _local_dependencies(screen, imports)
            locality[screen] = len(local) if any(file.parent == screen.parent for file in local) else 0
        return locality[screen]

    evidence = defaultdict(list)
    fallback = defaultdict(list)
    for route, targets in imports.items():
        if not is_route(route):
            continue
        by_folder = defaultdict(list)
        screens = sorted(screen for screen in targets if is_external_component(screen))
        for screen in screens:
            if screen.parent != scope and local_score(screen):
                by_folder[screen.parent].append(screen)
        if route.stem == "not-found" and len(screens) == 1 and not by_folder:
            screen = screens[0]
            if screen.parent != scope and all(
                target == screen and source.stem == "not-found" and is_route(source)
                for source, target in entries[screen.parent]
            ):
                fallback[screen.parent].append({"route": str(route), "screen": str(screen)})
        scores = {folder: max(map(local_score, screens)) for folder, screens in by_folder.items()}
        strongest = max(scores.values(), default=0)
        winners = [folder for folder, score in scores.items() if score == strongest]
        if len(winners) == 1:
            folder = winners[0]
            evidence[folder].extend({"route": str(route), "screen": str(screen)} for screen in by_folder[folder])

    ancestors = {parent for folder in evidence for parent in folder.parents}
    features = evidence.keys() - ancestors

    nested = defaultdict(list)
    for feature in sorted(features):
        for origin in evidence[feature]:
            screen = PurePosixPath(origin["screen"])
            for target in sorted(imports.get(screen, ())):
                folder = target.parent
                if (folder == scope or not is_external_component(target) or folder in ancestors
                        or any(parent in features for parent in target.parents)):
                    continue
                if entries[folder] == {(screen, target)} and local_score(target):
                    nested[folder].append({"route": origin["route"], "via": str(screen), "screen": str(target)})
    nested_ancestors = {parent for folder in nested for parent in folder.parents}
    nested_features = nested.keys() - nested_ancestors
    features.update(nested_features)
    evidence.update((folder, nested[folder]) for folder in nested_features)

    if fallback:
        blocked = features | {parent for folder in features for parent in folder.parents}
        candidates = {folder for folder in fallback
                      if folder not in blocked and not features.intersection(folder.parents)}
        fallback_ancestors = {parent for folder in candidates for parent in folder.parents}
        fallback_features = candidates - fallback_ancestors
        features.update(fallback_features)
        evidence.update((folder, fallback[folder]) for folder in fallback_features)

    groups = set()
    external = defaultdict(list)
    fixed = set(routers)
    fixed.update(PurePosixPath(entry["screen"]) for folder in nested_features for entry in nested[folder])
    ownership = {file: next((parent for parent in file.parents if parent in features), None)
                 for file in imports.keys() | {target for targets in imports.values() for target in targets}}
    for source, targets in imports.items():
        if in_router(source):
            fixed.update(target for target in targets if ownership[target] is not None)
            continue
        source_feature = ownership[source]
        for target in targets:
            feature = ownership[target]
            if feature is None or in_router(target):
                continue
            if feature != source_feature:
                external[str(target)].append(str(source))
                continue
            common = next(parent for parent in source.parents if target.is_relative_to(parent))
            if common != feature and source != target:
                groups.add(common)

    preserved = sorted(str(group) for group in groups if not groups.intersection(group.parents))
    boundaries = {str(folder): evidence[folder] for folder in sorted(features)}
    policy = {"features": {root: list(boundaries)} if boundaries else {},
              "fixed": [*sorted(map(str, fixed)), *preserved]}
    report = {"features": boundaries, "preservedDirectories": preserved,
              "externalConsumers": {file: sorted(external[file]) for file in sorted(external)}}
    return policy, report
