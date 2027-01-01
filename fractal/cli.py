from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path, PurePosixPath

from fractal import commit_advice, scan
from fractal.placement import plan
from fractal.registry import for_extension
from fractal.terraform.run import run as run_terraform


def main() -> int:
    arguments = sys.argv[1:]
    if arguments[:1] in (["scan"], ["detect"]):
        return scan.main(arguments[1:], detect_only=arguments[0] == "detect")
    if arguments[:1] == ["check-commit"]:
        return commit_advice.main(arguments[1:])
    parser = argparse.ArgumentParser(
        prog="fractal",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Plan file or Terraform module placement, or apply checked moves.",
        epilog="commands:\n"
               "  fractal detect --help        list languages and missing scanner dependencies\n"
               "  fractal scan --help          discover dependencies, preview or apply moves\n"
               "  fractal check-commit --help  review the layout of a proposed Git commit",
    )
    parser.add_argument("graph", help="Graph JSON path, -, or Terraform directory")
    parser.add_argument("--apply", action="store_true", help="Write checked moves and reference updates")
    parser.add_argument("--terraform", action="store_true", help="Scan Terraform modules instead of loading a graph")
    parser.add_argument("--allow-move", action="append", default=[], metavar="MODULE",
                        help="Mark a checkout-relative Terraform module private; repeat for more modules")
    args = parser.parse_args(arguments)
    try:
        print(json.dumps(_place(args), indent=2))
    except (ValueError, OSError, SyntaxError) as error:
        print(f"fractal: {error}", file=sys.stderr)
        return 2
    return 0


def _place(args: argparse.Namespace) -> dict:
    if args.terraform:
        return run_terraform(Path.cwd(), Path(args.graph), args.allow_move, args.apply)
    if args.allow_move:
        raise ValueError("--allow-move requires --terraform")
    if args.graph == "-":
        if args.apply:
            raise ValueError("--apply requires a graph file, not standard input")
        data = json.load(sys.stdin)
    else:
        with open(args.graph, encoding="utf-8") as source:
            data = json.load(source)
    if not args.apply:
        return plan(data)
    if isinstance(data, dict) and data.get("previewOnly"):
        raise ValueError("scanned graphs are preview only; supply a checked graph to apply moves")
    extensions = {PurePosixPath(entry["path"]).suffix for entry in data["files"]}
    language = for_extension(next(iter(extensions))) if extensions else None
    if (language is None or language.apply is None
            or any(for_extension(extension) is not language or extension not in language.apply_extensions
                   for extension in extensions)):
        raise ValueError("--apply requires a nonempty graph with one rewriter that supports every file")
    return language.apply(data, Path.cwd(), Path(args.graph))
