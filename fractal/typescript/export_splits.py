from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path, PurePosixPath

from fractal.typescript.feature_inference import ROUTE_EXTENSIONS

_FRAMEWORK_REEXPORTS = {"metadata", "generateMetadata", "viewport", "generateViewport", "generateStaticParams"}


def _client_bytes(snapshot: Path, files: set[str]) -> tuple[dict[str, dict[str, int]], set[str]]:
    sizes = defaultdict(lambda: defaultdict(int))
    routes = set()
    with snapshot.open(encoding="utf-8") as source:
        meta = json.loads(source.readline() or "null")
        if not isinstance(meta, dict) or meta.get("type") != "meta" or meta.get("schema_version") != 1:
            raise ValueError("expected a v1 JSON Lines export from next analyze export")
        count = meta.get("route_count")
        if type(count) is not int or count < 1 or count != meta.get("selected_routes"):
            raise ValueError("export the complete Next.js snapshot without --route")
        for number, line in enumerate(source, 2):
            if not line.strip():
                continue
            record = json.loads(line)
            if not isinstance(record, dict) or not isinstance(record.get("type"), str):
                raise ValueError(f"invalid Next.js analyzer record on line {number}")
            if record["type"] == "route":
                route = record.get("route")
                if not isinstance(route, str) or route in routes:
                    raise ValueError(f"invalid Next.js analyzer route on line {number}")
                routes.add(route)
            if record["type"] != "part":
                continue
            filename, path, route, size = (record.get(key) for key in ("filename", "source_path", "route", "size"))
            if (not all(isinstance(value, str) for value in (filename, path, route))
                    or type(size) is not int or size < 0):
                raise ValueError(f"invalid Next.js analyzer part on line {number}")
            if filename.startswith("[client-fs]/") and filename.endswith((".js", ".mjs")):
                prefix, _, file = path.partition("/")
                if prefix == "[project]" and file in files and size:
                    sizes[file][route] += size
    if len(routes) != count or any(by_route.keys() - routes for by_route in sizes.values()):
        raise ValueError("incomplete Next.js analyzer export: route records do not match the snapshot")
    return sizes, routes


def _page_entries(root: Path, files: set[str], routes: set[str]) -> dict[str, list[str]]:
    app = root / "app"
    router = PurePosixPath(app if app.is_dir() else root / "src/app")
    pages = defaultdict(list)
    layouts = defaultdict(list)
    for file in files:
        path = PurePosixPath(file)
        if (path.stem not in {"page", "layout"} or path.suffix not in ROUTE_EXTENSIONS
                or not path.is_relative_to(router)):
            continue
        folders = path.relative_to(router).parts[:-1]
        if any(part.startswith(("_", "@", "(.")) for part in folders):
            continue
        if path.stem == "layout":
            layouts[path.parent].append(file)
        else:
            route = "/" + "/".join(part for part in folders if not (part.startswith("(") and part.endswith(")")))
            if route in routes:
                pages[route].append(path)
    entries = {}
    for route, candidates in pages.items():
        if len(candidates) == 1:
            page, = candidates
            entries[route] = [str(page), *(layout for parent in page.parents for layout in layouts.get(parent, ()))]
    return entries


def _used_exports(entries: list[str], references: dict[str, list[dict]]) -> dict[str, set[str] | None]:
    # None means an opaque use; it subsumes every named request for the same file.
    seen = {}
    pending = [(entry, "default") for entry in entries]
    for entry in entries:
        for reference in references.get(entry, ()):
            if reference["kind"] == "reexport":
                pending.extend((reference["to"], imported) for exported, imported in reference["names"]
                               if exported in _FRAMEWORK_REEXPORTS)
    while pending:
        file, name = pending.pop()
        first = file not in seen
        if first:
            seen[file] = set()
        names = seen[file]
        if names is None or name in names:
            continue
        if name is None:
            seen[file] = None
        else:
            names.add(name)
        for reference in references.get(file, ()):
            target, kind = reference["to"], reference["kind"]
            if kind == "reexport":
                pending.extend((target, imported) for exported, imported in reference["names"]
                               if name is None or name == exported)
            elif kind == "opaque-reexport" or first and kind == "opaque":
                pending.append((target, None))
            elif first and kind == "import":
                pending.extend((target, imported) for imported in reference["names"])
    return seen


def suggest(root: Path, files: set[str], symbols: list[dict], snapshot: Path, minimum: int) -> list[dict]:
    sizes, routes = _client_bytes(snapshot, files)
    if not sizes:
        return []
    references = defaultdict(list)
    for reference in symbols:
        references[reference["from"]].append(reference)
    users = defaultdict(lambda: defaultdict(set))
    opaque = set()
    for page, entries in _page_entries(root, files, routes).items():
        for file, names in _used_exports(entries, references).items():
            if file not in sizes:
                continue
            if names is None:
                opaque.add(file)
            else:
                for name in names:
                    users[file][name].add(page)
    return _rank(users, sizes, opaque, minimum)


def _rank(users: dict, sizes: dict, opaque: set[str], minimum: int) -> list[dict]:
    ranked = []
    for file, exports in users.items():
        if file in opaque or len(exports) < 2:
            continue
        groups = defaultdict(list)
        for name, pages in exports.items():
            groups[tuple(sorted(pages))].append(name)
        if len(groups) < 2:
            continue
        observed = {page: sizes[file][page] for pages in groups for page in pages if page in sizes[file]}
        weight = max(observed.values(), default=0)
        if not weight or weight < minimum:
            continue
        ranked.append((weight, file, observed, groups))
    return [{"file": file, "clientBytesByRoute": dict(sorted(observed.items())),
             "groups": [{"exports": sorted(names), "pages": list(pages)} for pages, names in sorted(groups.items())]}
            for _, file, observed, groups in sorted(ranked, key=lambda item: (-item[0], item[1]))]
