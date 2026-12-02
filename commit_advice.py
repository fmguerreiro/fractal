from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import BinaryIO

from dependency_scan import _policy_path, _within

_TERRAFORM_TESTS = (".tftest.hcl", ".tftest.json", ".tfmock.hcl", ".tfmock.json")
_SUFFIXES = {
    "typescript": (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"),
    "python": (".py", ".pyi"),
    "terraform": (".tf", ".tf.json", *_TERRAFORM_TESTS),
}
_GIT = ("git", "--no-replace-objects", "-c", "core.fsmonitor=false", "-c", "core.splitIndex=false")


def _git(*args: str, check: bool = True, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([*_GIT, *args], capture_output=True, check=check, env=env)


def _head() -> str:
    result = _git("rev-parse", "--verify", "--quiet", "HEAD", check=False)
    if result.returncode == 1:
        return ""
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


def _candidate_tree(head: str, patch: bool, env: dict[str, str]) -> str:
    if patch:
        data = sys.stdin.buffer.read()
        if b"\n(whole-file change committed as in the worktree)\n" in data:
            raise ValueError("the commit draft omits whole-file changes")
        _git("read-tree", head or "--empty", env=env)
        if data:
            subprocess.run([*_GIT, "apply", "--cached", "--whitespace=nowarn", "-"],
                           input=data, capture_output=True, check=True, env=env)
    else:
        active = Path(os.fsdecode(_git("rev-parse", "--git-path", "index").stdout.removesuffix(b"\n")))
        if active.exists():
            shutil.copyfile(active, env["GIT_INDEX_FILE"])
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
    print(f"fractal-planner: {message}", file=sys.stderr)


def _code_advice(report: dict, changed: set[str]) -> None:
    moves = [move for move in report["preview"]["moves"] if move["from"] in changed]
    if moves and report["diagnostics"]:
        _say("dependency scan incomplete; unresolved references or skipped files may affect these suggestions")
    for move in moves:
        _say(f"consider moving {move['from']} -> {move['to']} ({move['reason']})")


def _terraform_advice(recommendations: dict, changed: set[str]) -> None:
    roots = {str(path.parent.parent if path.name.endswith(_TERRAFORM_TESTS) and path.parent.name == "tests"
                 else path.parent) for path in map(Path, changed)}
    if any(issue["root"] in roots for issue in recommendations["diagnostics"]):
        _say("Terraform layout scan incomplete for a changed module; no advice for that module")
    for group in recommendations["groups"]:
        blocks = group["blocks"]
        if group["kind"] == "group" and any(block["file"] in changed for block in blocks):
            addresses = ", ".join(block["address"] for block in blocks)
            _say(f"consider grouping {addresses} in {group['destination']} (review only)")
    for item in recommendations["extractions"]:
        if item["kind"] == "review_extraction" and roots.intersection(item["callers"]):
            _say(f"review shared module for {', '.join(item['blocks'])} across {', '.join(item['callers'])}")


def _advise(args: argparse.Namespace, directory: str, snapshot: Path, changed: set[str]) -> None:
    planner = Path(__file__).resolve().with_name("fractal_planner.py")
    command = [sys.executable, "-B", str(planner), "scan", args.language, directory]
    if args.language == "typescript":
        command.append("--candidate-snapshot")
    if args.policy is not None:
        command.extend(("--policy", _policy_path(args.policy)))
    elif args.language == "typescript":
        command.append("--infer-features")
    elif args.language == "terraform":
        command.append("--recommend")
    else:
        raise ValueError("Python commit advice requires --policy")
    for root in args.source_root:
        command.extend(("--source-root", _policy_path(root)))
    report = json.loads(subprocess.run(command, cwd=snapshot, capture_output=True, check=True).stdout)
    if args.language == "terraform":
        _terraform_advice(report["recommendations"], changed)
    else:
        _code_advice(report, changed)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="fractal_planner.py check-commit",
                                     description="Advise on layout in a proposed Git commit without changing its files.")
    parser.add_argument("language", choices=_SUFFIXES)
    parser.add_argument("directory", nargs="?", default=".", help="Checkout-relative source directory")
    parser.add_argument("--policy", help="Checkout-relative policy in the proposed commit; required for Python")
    parser.add_argument("--source-root", action="append", default=[], help="Python import root in the proposed commit")
    parser.add_argument("--patch", action="store_true", help="Read a Git patch from stdin and check it against HEAD")
    args = parser.parse_args(argv)
    try:
        directory = _policy_path(args.directory)
        if Path.cwd() != Path(os.fsdecode(_git("rev-parse", "--show-toplevel").stdout.rstrip(b"\n"))).resolve():
            raise ValueError("run check-commit from the worktree root")
        head = _head()
        with tempfile.TemporaryDirectory(prefix="fractal-commit-") as temporary:
            scratch = Path(temporary)
            env = _candidate_env(scratch)
            tree = _candidate_tree(head, args.patch, env)
            changed = {path for path in _changed_paths(head, tree, env)
                       if path.endswith(_SUFFIXES[args.language]) and _within(path, directory)}
            if changed:
                snapshot = scratch / "snapshot"
                snapshot.mkdir()
                _snapshot(tree, snapshot, env)
                _advise(args, directory, snapshot, changed)
    except subprocess.CalledProcessError as error:
        _say(f"commit layout check skipped: {os.fsdecode(error.stderr).strip()}")
    except (OSError, ValueError) as error:
        _say(f"commit layout check skipped: {error}")
    return 0
