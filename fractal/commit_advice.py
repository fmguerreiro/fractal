from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import BinaryIO

from fractal import detect, scan
from fractal.code_graph import policy_path, within
from fractal.inventory import EXCLUDED_DIRS
from fractal.registry import LANGUAGES
from fractal.terraform.scan import CONFIG_SUFFIXES, MOCK_SUFFIXES, TEST_SUFFIXES

_TERRAFORM_TESTS = (*TEST_SUFFIXES, *MOCK_SUFFIXES)
_SUFFIXES = {**{name: language.extensions for name, language in LANGUAGES.items()},
             "terraform": (*CONFIG_SUFFIXES, *_TERRAFORM_TESTS)}
_GIT = ("git", "--no-replace-objects", "-c", "core.fsmonitor=false", "-c", "core.splitIndex=false")
_USE_BASE = "use --base HEAD to check every uncommitted change, untracked files included"
_LISTED_PROBLEMS = 5


def _git(*args: str, check: bool = True, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([*_GIT, *args], capture_output=True, check=check, env=env)


def _head() -> str:
    result = _git("rev-parse", "--verify", "--quiet", "HEAD", check=False)
    if result.returncode == 1:
        return ""
    result.check_returncode()
    return result.stdout.strip().decode("ascii")


def _merge_base(revision: str) -> str:
    result = _git("merge-base", revision, "HEAD", check=False)
    if result.returncode == 1:
        raise ValueError(f"{revision} and HEAD share no history")
    result.check_returncode()
    return result.stdout.strip().decode("ascii")


def _candidate_env(scratch: Path) -> dict[str, str]:
    original = _git("rev-parse", "--path-format=absolute", "--git-path", "objects").stdout.removesuffix(b"\n")
    if b"\n" in original or b"\r" in original:
        raise ValueError("Git object directory contains a newline")
    objects = scratch / "objects"
    alternates = objects / "info" / "alternates"
    alternates.parent.mkdir(parents=True)
    alternates.write_bytes(original + b"\n")
    return {**os.environ, "GIT_INDEX_FILE": str(scratch / "index"), "GIT_OBJECT_DIRECTORY": str(objects)}


def _apply_patch(head: str, env: dict[str, str]) -> None:
    data = sys.stdin.buffer.read()
    if not data.strip():
        raise ValueError(f"the patch is empty, and git diff leaves out untracked files; {_USE_BASE}")
    if b"\n(whole-file change committed as in the worktree)\n" in data:
        raise ValueError(f"the commit draft omits whole-file changes; {_USE_BASE}")
    if not re.search(rb"^(diff --git |--- )", data, re.MULTILINE):
        raise ValueError("the input is not a unified diff, which happens when diff.external or color is set; "
                         f"pass git diff --no-ext-diff --no-color --binary, or {_USE_BASE}")
    _git("read-tree", head or "--empty", env=env)
    applied = subprocess.run([*_GIT, "apply", "--cached", "--whitespace=nowarn", "-"],
                             input=data, capture_output=True, env=env)
    if applied.returncode:
        raise ValueError(f"the patch does not apply to HEAD: {os.fsdecode(applied.stderr).strip()}; "
                         "for changes already committed, use --base <revision before them>")


def _candidate_tree(head: str, args: argparse.Namespace, env: dict[str, str]) -> str:
    if args.patch:
        _apply_patch(head, env)
    else:
        active = Path(os.fsdecode(_git("rev-parse", "--git-path", "index").stdout.removesuffix(b"\n")))
        if active.exists():
            # Git compares file times with the index's own to spot edits made right after staging.
            shutil.copy2(active, env["GIT_INDEX_FILE"])
        if args.base is not None:
            _git("add", "--all", env=env)
    return _git("write-tree", env=env).stdout.strip().decode("ascii")


def _changed_paths(head: str, tree: str, env: dict[str, str]) -> list[str]:
    if head:
        paths = _git("diff-tree", "-r", "-z", "--name-only", "--no-renames", "--no-relative", head, tree, "--", env=env)
    else:
        paths = _git("ls-tree", "-rz", "--full-tree", "--name-only", tree, env=env)
    return [os.fsdecode(path) for path in paths.stdout.split(b"\0")[:-1]]


def _write_blob(source: BinaryIO, destination: Path, size: int) -> None:
    with destination.open("xb") as output:
        while size:
            block = source.read(min(size, 64 * 1024))
            if not block:
                raise ValueError("incomplete blob from Git")
            output.write(block)
            size -= len(block)
    if source.read(1) != b"\n":
        raise ValueError("invalid blob separator from Git")


def _snapshot(tree: str, destination: Path, env: dict[str, str]) -> None:
    entries = _git("ls-tree", "-rz", "--full-tree", tree, env=env).stdout
    with subprocess.Popen([*_GIT, "cat-file", "--batch"], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env) as git:
        for entry in entries.split(b"\0")[:-1]:
            metadata, path = entry.split(b"\t", 1)
            mode, _, oid = metadata.split()
            target = destination / os.fsdecode(path)
            target.parent.mkdir(parents=True, exist_ok=True)
            if mode in {b"120000", b"160000"}:
                # Keep an unreadable boundary without following a staged link or gitlink.
                target.symlink_to(target.name)
                continue
            git.stdin.write(oid + b"\n")
            git.stdin.flush()
            header = git.stdout.readline().split()
            if len(header) != 3 or header[:2] != [oid, b"blob"]:
                raise ValueError(f"cannot read Git blob for {os.fsdecode(path)!r}")
            _write_blob(git.stdout, target, int(header[2]))


def _say(message: str) -> None:
    print(f"fractal: {message}", file=sys.stderr)


def _code_advice(report: dict, changed: set[str]) -> None:
    packages = report["graph"].get("unit") == "package"
    if packages:
        changed = {str(Path(path).parent) for path in changed}
        changed.intersection_update(entry["path"] for entry in report["graph"]["files"])
    moves = [move for move in report["preview"]["moves"] if move["from"] in changed]
    if report["diagnostics"]:
        _say("dependency scan incomplete; unresolved references or skipped files may affect this result")
    for move in moves:
        _say(f"consider moving {move['from']} -> {move['to']} ({move['reason']})")
    if not moves:
        unit = "package" if packages else "file"
        _say(f"no suggestions for {len(changed)} changed {unit}(s)")


def _incomplete_modules(diagnostics: list[dict], roots: set[str]) -> set[str]:
    problems: dict[str, list[str]] = {}
    for issue in diagnostics:
        if issue["root"] in roots:
            address = f" ({issue['address']})" if "address" in issue else ""
            problems.setdefault(issue["root"], []).append(
                f"{issue['file']}:{issue['line']} {issue['reason']}{address}")
    for root, found in problems.items():
        more = f"; and {len(found) - _LISTED_PROBLEMS} more" if len(found) > _LISTED_PROBLEMS else ""
        _say(f"no advice for Terraform module {root}; Fractal cannot analyze "
             f"{'; '.join(found[:_LISTED_PROBLEMS])}{more}")
    return set(problems)


def _terraform_advice(recommendations: dict, changed: set[str]) -> None:
    roots = {str(path.parent.parent if path.name.endswith(_TERRAFORM_TESTS) and path.parent.name == "tests"
                 else path.parent) for path in map(Path, changed)}
    analyzed = roots - _incomplete_modules(recommendations["diagnostics"], roots)
    advice = []
    for group in recommendations["groups"]:
        blocks = group["blocks"]
        if group["kind"] == "group" and any(block["file"] in changed for block in blocks):
            addresses = ", ".join(block["address"] for block in blocks)
            advice.append(f"consider grouping {addresses} in {group['destination']} (review only)")
    for item in recommendations["extractions"]:
        if item["kind"] == "review_extraction" and roots.intersection(item["callers"]):
            advice.append(f"review shared module for {', '.join(item['blocks'])} across {', '.join(item['callers'])}")
    if analyzed and not advice:
        advice.append(f"no suggestions for Terraform module(s) {', '.join(sorted(analyzed))}")
    for message in advice:
        _say(message)


def _advise(args: argparse.Namespace, directory: str, snapshot: Path, changed: set[str]) -> None:
    options = [args.language, directory]
    if args.policy is not None:
        options.extend(("--policy", policy_path(args.policy)))
    elif args.language == "terraform":
        options.append("--recommend")
    elif LANGUAGES[args.language].infer is not None:
        options.append("--infer-features")
    else:
        raise ValueError(f"{args.language.capitalize()} commit advice requires --policy")
    for root in args.source_root:
        options.extend(("--source-root", policy_path(root)))
    parsed = scan.parse_args(options)
    parsed.automatic = args.automatic
    report = scan.report(snapshot, parsed, snapshot=True)
    if args.language == "terraform":
        _terraform_advice(report["recommendations"], changed)
    else:
        _code_advice(report, changed)


def _detection(snapshot: Path, directory: str):
    snapshot = snapshot.resolve()
    path = snapshot / directory
    if any(part in EXCLUDED_DIRS for part in Path(directory).parts) or not path.is_dir() or path.resolve() != path:
        return None
    return detect.detect(snapshot, path)


def _auto_advice(args: argparse.Namespace, directory: str, snapshot: Path, previous: Path | None,
                 changed: set[str]) -> int:
    current = _detection(snapshot, directory)
    old = _detection(previous, directory) if previous is not None else None
    groups = {}
    for found in (current, old):
        if found is None:
            continue
        changed_files = changed.intersection(found.files)
        for representative, names in found.scanners().items():
            key = "terraform" if representative == "terraform" else LANGUAGES[representative].discover
            group = groups.setdefault(key, {"names": set(), "files": set(), "current": None})
            group["names"].update(names)
            suffixes = _SUFFIXES[representative]
            group["files"].update(path for path in changed_files if path.endswith(suffixes))
            if found is current:
                group["current"] = names

    failures = 0
    affected = False
    for group in sorted(groups.values(), key=lambda item: sorted(item["names"])):
        touched = group["files"]
        if not touched:
            continue
        affected = True
        label = ", ".join(sorted(group["names"]))
        _say(f"{label}:")
        names = group["current"]
        if not names:
            _say("no source files remain to scan")
            continue
        language = names[0]
        if language != "terraform" and args.policy is None and LANGUAGES[language].infer is None:
            _say(f"check did not run: {label} commit advice requires --policy")
            failures += 1
            continue
        missing = [(name, dependency) for name in names for dependency in detect.missing(name)]
        if missing:
            _say("check did not run: missing " + ", ".join(f"{name}: {dependency}" for name, dependency in missing))
            failures += 1
            continue
        options = argparse.Namespace(**{**vars(args), "language": language,
                                        "policy": None if language == "terraform" else args.policy,
                                        "source_root": args.source_root if language == "python" else []})
        try:
            _advise(options, directory, snapshot, touched)
        except (OSError, SyntaxError, ValueError, subprocess.CalledProcessError) as error:
            detail = os.fsdecode(error.stderr).strip() if isinstance(error, subprocess.CalledProcessError) else str(error)
            _say(f"check did not run: {detail}")
            failures += 1
    if not affected:
        _say(_nothing_to_check(args, directory))
    return int(bool(failures))


def _nothing_to_check(args: argparse.Namespace, directory: str) -> str:
    files = f"nothing to check: no {args.language} files under {directory}"
    if args.base is not None:
        return f"{files} changed since {args.base}"
    return f"{files} are {'in the patch' if args.patch else 'staged'}; {_USE_BASE}"


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="fractal check-commit",
                                     description="Advise on layout in a proposed Git commit without changing its files.")
    parser.add_argument("language", nargs="?", default="auto", help="Language or checkout-relative directory (default: auto)")
    parser.add_argument("directory", nargs="?", help="Checkout-relative source directory")
    parser.add_argument("--policy", help="Checkout-relative policy in the proposed commit; required for languages without inference")
    parser.add_argument("--source-root", action="append", default=[], help="Python import root in the proposed commit")
    candidate = parser.add_mutually_exclusive_group()
    candidate.add_argument("--base", metavar="REV", help="Check the worktree, untracked files included, against the "
                           "commit where it diverged from REV, instead of checking the index")
    candidate.add_argument("--patch", action="store_true", help="Read a Git patch from stdin and check it against HEAD")
    args = parser.parse_args(argv)
    scan.select_language(parser, args)
    try:
        directory = policy_path(args.directory)
        if Path.cwd() != Path(os.fsdecode(_git("rev-parse", "--show-toplevel").stdout.rstrip(b"\n"))).resolve():
            raise ValueError("run check-commit from the worktree root")
        head = _head()
        base = head if args.base is None else _merge_base(args.base)
        with tempfile.TemporaryDirectory(prefix="fractal-commit-") as temporary:
            scratch = Path(temporary)
            env = _candidate_env(scratch)
            tree = _candidate_tree(head, args, env)
            suffixes = detect.SUFFIXES if args.language == "auto" else _SUFFIXES[args.language]
            changed = {path for path in _changed_paths(base, tree, env)
                       if path.endswith(suffixes) and within(path, directory)}
            if not changed:
                _say(_nothing_to_check(args, directory))
                return 0
            snapshot = scratch / "snapshot"
            snapshot.mkdir()
            _snapshot(tree, snapshot, env)
            if args.language == "auto":
                previous = None
                if base and any((snapshot / path).is_symlink() or not (snapshot / path).is_file()
                                for path in changed):
                    previous = scratch / "previous"
                    previous.mkdir()
                    _snapshot(base, previous, env)
                return _auto_advice(args, directory, snapshot, previous, changed)
            _advise(args, directory, snapshot, changed)
    except subprocess.CalledProcessError as error:
        _say(f"commit layout check did not run: {os.fsdecode(error.stderr).strip()}")
        return 1
    except (OSError, SyntaxError, ValueError) as error:
        _say(f"commit layout check did not run: {error}")
        return 1
    return 0
