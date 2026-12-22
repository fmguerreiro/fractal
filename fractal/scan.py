from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from fractal import code_graph
from fractal.inventory import SOURCE_SUFFIXES, list_sources
from fractal.placement import plan
from fractal.python.scan import discover as discover_python
from fractal.terraform.run import run as run_terraform
from fractal.typescript.export_splits import suggest
from fractal.typescript.scan import discover as discover_typescript


def _parser() -> argparse.ArgumentParser:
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
    return parser


def _check_options(args: argparse.Namespace) -> None:
    if args.infer_features and (args.language != "typescript" or args.policy is not None):
        raise ValueError("--infer-features requires a TypeScript scan without --policy")
    if args.recommend and args.language != "terraform":
        raise ValueError("--recommend requires Terraform")
    if args.bundle_analysis is not None and args.language != "typescript":
        raise ValueError("--bundle-analysis requires a TypeScript scan")
    if args.min_split_bytes is not None and (args.bundle_analysis is None or args.min_split_bytes < 0):
        raise ValueError("--min-split-bytes requires --bundle-analysis and a nonnegative byte count")


def _sort_diagnostics(diagnostics: list[dict]) -> list[dict]:
    return sorted(diagnostics, key=lambda issue: (issue["file"], issue["line"], issue["reason"]))


def _scan_terraform(root: Path, directory: Path, args: argparse.Namespace) -> dict:
    if args.policy is not None or args.source_root:
        raise ValueError("--policy and --source-root are only for code scans")
    found = run_terraform(root, directory, args.allow_move, False, args.recommend)
    report = {"graph": {key: found[key] for key in ("modules", "calls")},
              "preview": {key: found[key] for key in ("moves", "pinned")},
              "diagnostics": _sort_diagnostics(found["diagnostics"])}
    if args.recommend:
        report["recommendations"] = found["recommendations"]
    return report


def _scan_code(root: Path, directory: Path, args: argparse.Namespace) -> dict:
    if args.allow_move or (args.source_root and args.language != "python"):
        raise ValueError("--allow-move requires Terraform; --source-root requires Python")
    bundle = args.bundle_analysis
    files, diagnostics, linked_files = list_sources(
        root, directory, SOURCE_SUFFIXES[args.language], follow_links=bundle is not None)
    if not files:
        raise ValueError(f"no {args.language} source files under {directory.relative_to(root)}")
    if args.language == "python":
        roots_by_file, edges, issues = discover_python(root, directory, files, args.source_root)
    else:
        scanned = discover_typescript(root, directory, files, snapshot=args.candidate_snapshot,
                                      collect_symbols=bundle is not None, linked_files=linked_files)
        edges, issues = scanned["edges"], scanned["diagnostics"]
        roots_by_file = dict.fromkeys(files, directory.relative_to(root).as_posix())
    graph, inference = code_graph.build(roots_by_file, edges, code_graph.load_policy(args.policy), args.infer_features)
    report = {"graph": graph, "preview": plan(graph), "diagnostics": _sort_diagnostics(diagnostics + issues)}
    if inference is not None:
        report["inference"] = inference
    if bundle is not None:
        minimum = args.min_split_bytes if args.min_split_bytes is not None else 1024
        report["exportSplits"] = suggest(directory.relative_to(root), set(files).union(linked_files),
                                         scanned["symbols"], bundle, minimum)
    return report


def main(argv: list[str]) -> int:
    args = _parser().parse_args(argv)
    root = Path.cwd().resolve()
    try:
        _check_options(args)
        directory = (root / args.directory).absolute()
        if directory.resolve() != directory or not directory.is_relative_to(root) or not directory.is_dir():
            raise ValueError("scan directory must be a real directory inside the checkout")
        scan = _scan_terraform if args.language == "terraform" else _scan_code
        print(json.dumps(scan(root, directory, args), indent=2))
    except (OSError, SyntaxError, ValueError) as error:
        print(f"fractal-planner: {error}", file=sys.stderr)
        return 2
    return 0
