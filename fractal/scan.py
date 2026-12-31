from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from fractal import code_graph, rewrite
from fractal.inventory import list_sources
from fractal.language import ScanContext
from fractal.placement import plan
from fractal.registry import LANGUAGES
from fractal.terraform.run import run as run_terraform


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="fractal scan", description="Discover dependencies and preview moves. Only --apply writes files.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--diff", action="store_true", help="Show validated source edits without writing them")
    mode.add_argument("--apply", action="store_true", help="Apply validated moves and reference edits")
    parser.add_argument("language", choices=(*LANGUAGES, "terraform"))
    parser.add_argument("directory", nargs="?", type=Path, default=Path("."))
    parser.add_argument("--source-root", action="append", default=[], metavar="PATH",
                        help="Python import root relative to the checkout; repeat to override discovery")
    parser.add_argument("--policy", type=Path, help="Optional JSON placement policy for code scans")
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
    return parser.parse_args(argv)


def _check_options(args: argparse.Namespace) -> None:
    if args.infer_features and (args.language not in LANGUAGES or LANGUAGES[args.language].infer is None
                                or args.policy is not None):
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


def _scan_code(root: Path, directory: Path, args: argparse.Namespace, snapshot: bool) -> dict:
    if args.allow_move or (args.source_root and args.language != "python"):
        raise ValueError("--allow-move requires Terraform; --source-root requires Python")
    language = LANGUAGES[args.language]
    before = None
    if args.diff or args.apply:
        files, before = rewrite.capture(root, language, args.policy)
        diagnostics, linked_files = [], []
    else:
        files, diagnostics, linked_files = list_sources(
            root, directory, language.extensions, follow_links=args.bundle_analysis is not None)
    if not files:
        raise ValueError(f"no {args.language} source files under {directory.relative_to(root)}")
    context = ScanContext(root, directory, files, snapshot, linked_files, args)
    discovery = language.discover(context)
    policy = code_graph.load_policy(root / args.policy if args.policy is not None else None)
    if before is not None and policy.get("sharedHomes"):
        raise ValueError("sharedHomes requires an updated policy after moving; use a preview scan")
    graph, inference = code_graph.build(discovery, policy, language, args.infer_features)
    report = {"graph": graph, "preview": plan(graph),
              "diagnostics": _sort_diagnostics(diagnostics + discovery.diagnostics)}
    if inference is not None:
        report["inference"] = inference
    if discovery.extra_report is not None:
        report.update(discovery.extra_report())
    if before is not None:
        rewrite.execute(context, discovery, before, report, policy, language)
    return report


def report(root: Path, args: argparse.Namespace, snapshot: bool = False) -> dict:
    """Scan below root; a snapshot scan reads nothing outside it."""
    root = root.resolve()
    _check_options(args)
    directory = (root / args.directory).absolute()
    if directory.resolve() != directory or not directory.is_relative_to(root) or not directory.is_dir():
        raise ValueError("scan directory must be a real directory inside the checkout")
    if args.diff or args.apply:
        if snapshot or directory != root or args.policy is None:
            raise ValueError("--diff and --apply require a full checkout scan with --policy")
        checkout = next((p for p in (root, *root.parents) if (p / ".git").exists()), root)
        if checkout != root:
            raise ValueError(f"run --diff or --apply from the checkout root: {checkout}")
        if args.language not in LANGUAGES or LANGUAGES[args.language].rewrite is None:
            raise ValueError(f"{args.language} does not support --diff or --apply from a scan")
        if sys.platform == "win32":
            raise ValueError("scan rewrites require POSIX file locking")
        from fractal.transaction import locked
        with locked(root, recover=args.apply):
            return _scan_code(root, directory, args, snapshot)
    if args.language == "terraform":
        return _scan_terraform(root, directory, args)
    return _scan_code(root, directory, args, snapshot)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    try:
        print(json.dumps(report(Path.cwd(), args), indent=2))
    except (OSError, SyntaxError, ValueError) as error:
        print(f"fractal: {error}", file=sys.stderr)
        return 2
    return 0
