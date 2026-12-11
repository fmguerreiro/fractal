from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path, PurePosixPath
from typing import Any


_EXCLUDED = {".git", ".venv", "venv", "node_modules", ".next", ".turbo", ".worktrees",
             "__pycache__", "build", "dist", "coverage", ".mypy_cache", ".ruff_cache",
             ".pytest_cache", ".terraform", ".direnv", ".hypothesis"}
_TS_SUFFIXES = {".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"}
_PY_SUFFIXES = {".py", ".pyi"}
_NON_OWNER_DIRS = {"test", "tests", "__tests__", "stories", ".storybook", "e2e", "scripts"}
_TEST_NAMES = re.compile(r"(?:^test_|_test\.py$|^conftest\.py$|\.(?:test|spec|stories)\.)")


def _within(path: str, prefix: str) -> bool:
    return path == prefix or prefix == "." or path.startswith(prefix + "/")


def _policy_path(value: Any) -> str:
    if not isinstance(value, str) or not value or "\\" in value:
        raise ValueError("scan policy paths must be normalized and checkout-relative")
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or str(path) != value:
        raise ValueError(f"scan policy path must be normalized and checkout-relative: {value}")
    return value


def _paths(value: Any, name: str) -> list[str]:
    if not isinstance(value, list):
        raise ValueError(f"scan policy {name} must be an array of paths")
    return [_policy_path(path) for path in value]


def _load_policy(path: Path | None) -> dict:
    if path is None:
        return {}
    with path.open(encoding="utf-8") as source:
        value = json.load(source)
    if not isinstance(value, dict) or value.keys() - {"features", "movable", "fixed", "sharedHomes"}:
        raise ValueError("scan policy must contain only features, movable, fixed, or sharedHomes")
    return value


def _linked_target(root: Path, path: Path) -> Path | None:
    try:
        target = path.resolve()
    except RuntimeError:
        return None  # Python versions before 3.13 raise for symlink loops.
    if target.is_relative_to(root) and not any(part.lower() in _EXCLUDED for part in target.relative_to(root).parts):
        return target
    return None


def _inventory(root: Path, directory: Path, suffixes: set[str], *,
               follow_links: bool = False) -> tuple[list[str], list[dict], list[str]]:
    def fail(error: OSError):
        raise error

    files = []
    diagnostics = []
    linked_files = set()
    walked = set()
    pending = [directory]
    for start in pending:
        for parent, dirs, names in os.walk(start, onerror=fail):
            base = Path(parent)
            if follow_links:
                stat = base.stat()
                identity = (stat.st_dev, stat.st_ino)
                if identity in walked:
                    dirs.clear()
                    continue
                walked.add(identity)
            dirs[:] = sorted(set(dirs) - _EXCLUDED)
            for name in [*dirs, *(name for name in sorted(names) if Path(name).suffix in suffixes)]:
                path = base / name
                relative = path.relative_to(root).as_posix()
                if path.is_symlink():
                    target = _linked_target(root, path) if follow_links else None
                    if target is not None and target.is_dir():
                        pending.append(target)
                    elif target is not None and target.suffix in suffixes and target.is_file():
                        linked_files.add(target.relative_to(root).as_posix())
                    else:
                        diagnostics.append({"file": relative, "line": 1, "reason": "symbolic path not scanned"})
                elif name not in dirs and path.is_file():
                    if start == directory:
                        files.append(relative)
                    else:
                        linked_files.add(relative)
    return sorted(files), diagnostics, sorted(linked_files.difference(files))


def _run_typescript(root: Path, directory: Path, files: list[str], *,
                    snapshot: bool, collect_symbols: bool, linked_files: list[str]) -> dict:
    configs = (directory / "tsconfig.json", directory / "jsconfig.json")
    config = next((path for path in configs if path.exists() or path.is_symlink()), None)
    if config is None:
        if not any(path.is_file() and not path.is_symlink() for path in directory.glob("next.config.*")):
            raise ValueError(f"expected tsconfig.json, jsconfig.json, or next.config.* in {directory.relative_to(root)}")
    elif not config.is_file() or config.is_symlink():
        raise ValueError(f"expected a regular configuration file: {config.relative_to(root)}")
    request = {"root": str(root), "directory": str(directory), "config": str(config) if config else None,
               "files": files, "snapshot": snapshot, "collectSymbols": collect_symbols, "linkedFiles": linked_files}
    if collect_symbols:
        request["excludedDirs"] = sorted(_EXCLUDED)
    helper = Path(__file__).with_name("typescript_scan.js")
    try:
        result = subprocess.run(["node", helper], input=json.dumps(request), capture_output=True,
                                text=True, check=False)
    except FileNotFoundError as error:
        raise ValueError("TypeScript scan requires Node.js") from error
    if result.returncode:
        raise ValueError(f"TypeScript scan failed: {result.stderr.strip()}")
    return json.loads(result.stdout)


def _owns(file: str) -> bool:
    parts = PurePosixPath(file).parts
    return not (_NON_OWNER_DIRS.intersection(parts[:-1]) or _TEST_NAMES.search(parts[-1]))


def _code_graph(roots_by_file: dict[str, str], raw_edges: list[dict], policy: dict,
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
        from feature_inference import infer

        policy, inference = infer(next(iter(roots_by_file.values())), edges)
    roots = {path: {"id": path, "path": path} for path in sorted(set(roots_by_file.values()))}
    for path, features in mapping("features").items():
        if path not in roots:
            raise ValueError(f"unknown scan policy root: {path}")
        roots[path]["features"] = _paths(features, "features")
    movable = _paths(policy.get("movable", []), "movable")
    fixed = _paths(policy.get("fixed", []), "fixed")
    shared_homes = {_policy_path(file): _policy_path(home) for file, home in mapping("sharedHomes").items()}
    if missing := shared_homes.keys() - roots_by_file.keys():
        raise ValueError("unknown shared-home files: " + ", ".join(sorted(missing)))
    files = []
    for file, root in sorted(roots_by_file.items()):
        path = PurePosixPath(file)
        eligible = (path.suffix in {".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"} and not file.endswith(".d.ts")
                    and path.name not in {"__init__.py", "__main__.py"} and _owns(file))
        opted_in = (file in shared_homes or any(_within(file, p) for p in movable)
                    or any(_within(file, p) for p in roots[root].get("features", [])))
        entry = {"id": file, "path": file, "root": root, "placement": "fixed"}
        if eligible and opted_in and not any(_within(file, p) for p in fixed):
            entry["placement"] = "shareable" if owners[file] > 1 or file in shared_homes else "private"
            if file in shared_homes:
                entry["sharedHome"] = shared_homes[file]
        elif file in shared_homes:
            raise ValueError(f"shared-home file is fixed: {file}")
        files.append(entry)
    graph = {"schemaVersion": 1, "caseSensitive": sys.platform not in {"darwin", "win32"},
             "previewOnly": True, "roots": list(roots.values()), "files": files, "edges": edges}
    return graph, inference


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="fractal_planner.py scan", description="Discover dependencies and preview moves without writing project files.")
    parser.add_argument("language", choices=("typescript", "python", "terraform"))
    parser.add_argument("directory", nargs="?", type=Path, default=Path("."))
    parser.add_argument("--source-root", action="append", default=[], metavar="PATH",
                        help="Python import root relative to the checkout; repeat to override discovery")
    parser.add_argument("--policy", type=Path, help="Optional JSON placement policy for Python or TypeScript")
    parser.add_argument("--infer-features", action="store_true",
                        help="Preview feature boundaries from TypeScript Next.js App Router imports")
    parser.add_argument("--bundle-analysis", type=Path, metavar="JSONL",
                        help="Rank Next.js export split candidates using next analyze export")
    parser.add_argument("--min-split-bytes", type=int, metavar="BYTES",
                        help="Minimum attributed client bytes on one page for a split candidate (default: 1024)")
    parser.add_argument("--allow-move", action="append", default=[], metavar="MODULE",
                        help="Mark a Terraform module as private; repeat for more modules")
    parser.add_argument("--recommend", action="store_true",
                        help="Review Terraform resource grouping and repeated components")
    parser.add_argument("--candidate-snapshot", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    root = Path.cwd().resolve()
    try:
        if args.infer_features and (args.language != "typescript" or args.policy is not None):
            raise ValueError("--infer-features requires a TypeScript scan without --policy")
        if args.recommend and args.language != "terraform":
            raise ValueError("--recommend requires Terraform")
        if args.bundle_analysis is not None and args.language != "typescript":
            raise ValueError("--bundle-analysis requires a TypeScript scan")
        if args.min_split_bytes is not None and (args.bundle_analysis is None or args.min_split_bytes < 0):
            raise ValueError("--min-split-bytes requires --bundle-analysis and a nonnegative byte count")
        inference = None
        directory = (root / args.directory).absolute()
        if directory.resolve() != directory or not directory.is_relative_to(root) or not directory.is_dir():
            raise ValueError("scan directory must be a real directory inside the checkout")
        if args.language == "terraform":
            if args.policy is not None or args.source_root:
                raise ValueError("--policy and --source-root are only for code scans")
            from terraform_adapter import run

            report = run(root, directory, args.allow_move, False, args.recommend)
            terraform_recommendations = report.get("recommendations")
            graph = {key: report[key] for key in ("modules", "calls")}
            diagnostics = report["diagnostics"]
            preview = {key: report[key] for key in ("moves", "pinned")}
        else:
            if args.allow_move or (args.source_root and args.language != "python"):
                raise ValueError("--allow-move requires Terraform; --source-root requires Python")
            is_python = args.language == "python"
            files, diagnostics, linked_files = _inventory(
                root, directory, _PY_SUFFIXES if is_python else _TS_SUFFIXES,
                follow_links=args.bundle_analysis is not None)
            if not files:
                raise ValueError(f"no {args.language} source files under {directory.relative_to(root)}")
            if is_python:
                from python_scan import discover

                roots_by_file, edges, issues = discover(root, directory, files, args.source_root)
            else:
                scanned = _run_typescript(root, directory, files, snapshot=args.candidate_snapshot,
                                          collect_symbols=args.bundle_analysis is not None, linked_files=linked_files)
                edges, issues = scanned["edges"], scanned["diagnostics"]
                scan_root = directory.relative_to(root).as_posix()
                roots_by_file = dict.fromkeys(files, scan_root)
            diagnostics.extend(issues)
            graph, inference = _code_graph(roots_by_file, edges, _load_policy(args.policy), args.infer_features)
            from fractal_planner import plan

            preview = plan(graph)
        diagnostics.sort(key=lambda issue: (issue["file"], issue["line"], issue["reason"]))
        report = {"graph": graph, "preview": preview, "diagnostics": diagnostics}
        if inference is not None:
            report["inference"] = inference
        if args.recommend:
            report["recommendations"] = terraform_recommendations
        if args.bundle_analysis is not None:
            from export_splits import suggest

            minimum = args.min_split_bytes if args.min_split_bytes is not None else 1024
            report["exportSplits"] = suggest(Path(scan_root), set(files).union(linked_files),
                                            scanned["symbols"], args.bundle_analysis, minimum)
        print(json.dumps(report, indent=2))
    except (OSError, SyntaxError, ValueError) as error:
        print(f"fractal-planner: {error}", file=sys.stderr)
        return 2
    return 0
