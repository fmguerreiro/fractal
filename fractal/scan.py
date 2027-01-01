from __future__ import annotations

import argparse
import json
import sys
from copy import copy
from pathlib import Path

from fractal import code_graph, detect, rewrite
from fractal.inventory import list_sources
from fractal.language import Discovery, ScanContext
from fractal.placement import plan
from fractal.registry import LANGUAGES
from fractal.terraform.run import run as run_terraform


def select_language(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.language not in LANGUAGES and args.language not in ("terraform", "auto"):
        if args.directory is not None:
            parser.error(f"unknown language: {args.language}")
        args.directory, args.language = args.language, "auto"
    if args.directory is None:
        args.directory = "."
    args.automatic = args.language == "auto"


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="fractal scan", description="Discover dependencies and preview moves. Only --apply writes files.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--diff", action="store_true", help="Show validated code edits without writing them")
    mode.add_argument("--apply", action="store_true", help="Apply validated moves and reference edits")
    mode.add_argument("--format", choices=("json", "markdown"), default="json",
                      help="Preview output format (default: json)")
    parser.add_argument("language", nargs="?", default="auto",
                        help="Language or directory (default: auto). Languages: " + ", ".join((*LANGUAGES, "terraform")))
    parser.add_argument("directory", nargs="?", help="Checkout-relative source directory")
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
                        help="Mark a checkout-relative Terraform module private; repeat for more modules. "
                             "Use scan terraform --apply to write moves")
    parser.add_argument("--recommend", action="store_true",
                        help="Review Terraform resource grouping and repeated components")
    args = parser.parse_args(argv)
    select_language(parser, args)
    args.directory = Path(args.directory)
    return args


def _check_options(args: argparse.Namespace) -> None:
    if args.format == "markdown" and (args.recommend or args.bundle_analysis is not None):
        raise ValueError("--recommend and --bundle-analysis require JSON output; omit --format markdown")
    if args.infer_features and (args.language not in ("auto", "typescript") or args.policy is not None):
        raise ValueError("--infer-features requires a TypeScript scan without --policy")
    if args.recommend and args.language not in ("auto", "terraform"):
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
    found = run_terraform(root, directory, args.allow_move, args.apply, args.recommend)
    report = {"graph": {key: found[key] for key in ("modules", "calls")},
              "preview": {key: found[key] for key in ("moves", "pinned")},
              "diagnostics": _sort_diagnostics(found["diagnostics"])}
    if args.recommend:
        report["recommendations"] = found["recommendations"]
    if args.apply:
        report["rewritten"] = found["rewritten"]
    return report


def _scan_code(context: ScanContext, policy: dict, diagnostics: list[dict]) -> tuple[dict, Discovery]:
    args = context.args
    language = LANGUAGES[args.language]
    if not context.files:
        raise ValueError(f"no {args.language} source files under {context.directory.relative_to(context.root)}")
    discovery = language.discover(context)
    graph, inference = code_graph.build(discovery, policy, language, args.infer_features)
    report = {"graph": graph, "preview": plan(graph),
              "diagnostics": _sort_diagnostics(diagnostics + discovery.diagnostics)}
    if inference is not None:
        report["inference"] = inference
    if discovery.extra_report is not None:
        report.update(discovery.extra_report())
    return report, discovery


def _summary(found: detect.Detection) -> dict:
    languages = {name: {"files": len(found.languages[name]), "missing": detect.missing(name), "scanner": scanner}
                 for scanner, names in found.scanners().items() for name in names}
    return {"languages": languages, "diagnostics": _sort_diagnostics(found.diagnostics)}


def _options(args: argparse.Namespace, name: str) -> argparse.Namespace:
    if args.language != "auto":
        return args
    selected = copy(args)
    selected.language = name
    selected.infer_features = args.infer_features and name == "typescript"
    if name != "python":
        selected.source_root = []
    if name == "terraform":
        selected.policy = None
    return selected


def _require_rewrite(name: str) -> None:
    if name == "terraform":
        raise ValueError("automatic rewrites cannot include Terraform; preview moves with scan terraform --allow-move MODULE")
    if LANGUAGES[name].rewrite is None:
        raise ValueError(f"{name} does not support --diff or --apply from a scan")


def _run(root: Path, directory: Path, args: argparse.Namespace, snapshot: bool) -> dict:
    found = detect.detect(root, directory) if args.language == "auto" else None
    groups = found.scanners() if found else {args.language: [args.language]}
    result = _summary(found) if found else {}
    reports, errors = {}, {}
    writing = args.diff or args.apply
    if found:
        for enabled, name in ((args.infer_features, "typescript"), (args.source_root, "python"),
                              (args.recommend or args.allow_move, "terraform")):
            if enabled and name not in groups:
                raise ValueError(f"no {name} sources detected for the requested options")
    elif args.language != "terraform" and (args.allow_move or (args.source_root and args.language != "python")):
        raise ValueError("--allow-move requires Terraform; --source-root requires Python")

    before = None
    plans = []
    if writing:
        if found and found.diagnostics:
            raise ValueError(f"{found.diagnostics[0]['file']}: symbolic path not scanned")
        if not groups:
            raise ValueError("no supported source files to rewrite")
        if found:
            for name in groups:
                _require_rewrite(name)
        languages = [LANGUAGES[name] for name in groups]
        before = rewrite.capture(root, languages, args.policy)
    policy = None
    for name, names in groups.items():
        selected = _options(args, name)
        try:
            if found:
                missing = {dep for item in names for dep in result["languages"][item]["missing"]}
                if missing:
                    raise ValueError("missing " + ", ".join(sorted(missing)))
            if name == "terraform":
                reports[name] = _scan_terraform(root, directory, selected)
                continue
            if policy is None:
                policy = code_graph.load_policy(root / args.policy) if args.policy is not None else {"movable": ["."]}
                if writing and policy.get("sharedHomes"):
                    raise ValueError("sharedHomes requires an updated policy after moving; use a preview scan")
            extensions = LANGUAGES[name].extensions
            diagnostics, linked = [], []
            if before is not None:
                files = sorted(file for file in before if file.endswith(extensions))
            elif found:
                files = [file for file in found.files if file.endswith(extensions)]
            else:
                files, diagnostics, linked = list_sources(
                    root, directory, extensions, follow_links=args.bundle_analysis is not None)
            context = ScanContext(root, directory, files, snapshot, linked, selected)
            reports[name], discovery = _scan_code(context, policy, diagnostics)
            if writing:
                plans.append(rewrite.prepare(context, discovery, reports[name]))
        except (OSError, SyntaxError, ValueError) as error:
            if not found or writing:
                raise
            errors[name] = str(error)
    if before is not None:
        for name, diff in rewrite.execute(plans, before, policy, found).items():
            reports[name]["diff"] = diff
    if not found:
        return reports[args.language]
    return {**result, "reports": reports, "errors": errors}


def _directory(root: Path, path: Path) -> Path:
    directory = (root / path).absolute()
    if directory.resolve() != directory or not directory.is_relative_to(root) or not directory.is_dir():
        raise ValueError("scan directory must be a real directory inside the checkout")
    return directory


def report(root: Path, args: argparse.Namespace, snapshot: bool = False) -> dict:
    """Scan below root; a snapshot scan reads nothing outside it."""
    root = root.resolve()
    _check_options(args)
    directory = _directory(root, args.directory)
    if args.diff or args.apply:
        terraform = args.language == "terraform"
        if snapshot:
            raise ValueError("snapshot scans are read-only")
        if terraform:
            if args.diff:
                raise ValueError("preview Terraform moves without --diff")
            if args.recommend:
                raise ValueError("--recommend cannot be combined with --apply")
        elif directory != root or args.policy is None:
            raise ValueError("--diff and --apply require a full checkout scan with --policy")
        elif args.language != "auto":
            _require_rewrite(args.language)
        checkout = next((p for p in (root, *root.parents) if (p / ".git").exists()), root)
        if checkout != root:
            raise ValueError(f"run --diff or --apply from the checkout root: {checkout}")
        if sys.platform == "win32":
            raise ValueError("scan rewrites require POSIX file locking")
        from fractal.transaction import locked
        with locked(root, recover=args.apply and not terraform):
            if terraform:
                return _scan_terraform(root, directory, args)
            return _run(root, directory, args, snapshot)
    return _run(root, directory, args, snapshot)


def main(argv: list[str], *, detect_only: bool = False) -> int:
    root = Path.cwd()
    try:
        if detect_only:
            parser = argparse.ArgumentParser(prog="fractal detect", description="List languages without running scanners.")
            parser.add_argument("directory", nargs="?", type=Path, default=Path("."))
            result = _summary(detect.detect(root, _directory(root, parser.parse_args(argv).directory)))
        else:
            args = parse_args(argv)
            result = report(root, args)
        if not detect_only and args.format == "markdown":
            from fractal.markdown import render
            sys.stdout.buffer.write((render(result, args.language) + "\n").encode("utf-8"))
        else:
            print(json.dumps(result, indent=2))
        return 2 if result.get("errors") else 0
    except (OSError, SyntaxError, ValueError) as error:
        print(f"fractal: {error}", file=sys.stderr)
        return 2
