"""Plan and apply Terraform directory moves without running Terraform."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from pathlib import Path

_SYNTAX = Path(__file__).resolve().with_name("terraform_syntax")
_CONFIG = (".tf", ".tf.json")
_TEST = (".tftest.hcl", ".tftest.json")
_EXCLUDED = {".git", ".terraform", ".worktrees", "node_modules", ".venv", "__pycache__"}
_TEXT = {".md", ".rst", ".adoc", ".txt", ".yaml", ".yml", ".sh", ".toml"}
_PATH = re.compile(rb"(?<![\w./-])/?(?:[\w.-]+/)+[\w.-]+(?:/[\w.-]+)*")
_TEMPLATE_IO = re.compile(rb"\b(?:file\w*|templatefile|abspath|pathexpand)\s*\(")


@dataclass(frozen=True)
class Reference:
    file: Path
    owner: Path
    target: Path
    label: str
    line: int
    start: int
    end: int
    test: bool

    def report(self) -> dict:
        return {"from": self.owner.as_posix(), "to": self.target.as_posix(), "label": self.label,
                "file": self.file.as_posix(), "line": self.line, "test": self.test}


def _walk(root: Path):
    def fail(error: OSError):
        raise error

    for directory, dirs, files in os.walk(root, onerror=fail):
        yield Path(directory).relative_to(root), dirs, files
        dirs[:] = sorted(set(dirs) - _EXCLUDED)


def _norm(path: Path) -> Path:
    return Path(os.path.normpath(path))


def _root_marker(name: str) -> bool:
    return name == ".terraform" or name == ".terraform.tfstate.lock.info" or name.endswith(
        (".tfvars", ".tfvars.json", ".tfstate", ".tfstate.backup")
    )


def _scan(root: Path, paths: list[Path], evidence: bool = False) -> list[dict]:
    if not paths:
        return []
    request = json.dumps({"root": str(root), "paths": [p.as_posix() for p in paths], "evidence": evidence})
    try:
        run = subprocess.run(["go", "run", "-mod=readonly", "."], cwd=_SYNTAX, input=request,
                             text=True, capture_output=True, check=False, env={**os.environ, "GOWORK": "off"})
    except FileNotFoundError as error:
        raise ValueError("Terraform mode requires Go 1.23 or newer") from error
    if run.returncode:
        raise ValueError(f"Terraform syntax scan failed: {run.stderr.strip()}")
    return json.loads(run.stdout)


def _test_owner(file: Path, modules: set[Path]) -> Path | None:
    parents = [file.parent]
    if file.parent.name == "tests":
        parents.append(file.parent.parent)
    matches = [parent for parent in parents if parent in modules]
    return matches[0] if len(matches) == 1 else None


def _text_references(root: Path, files: list[Path], candidates: set[Path]) -> dict[Path, Path]:
    referenced = {}
    for file in files:
        for match in _PATH.finditer((root / file).read_bytes()):
            raw = Path(os.fsdecode(match[0].rstrip(b".")))
            if raw.is_absolute():
                locations = [raw.relative_to(root)] if raw.is_relative_to(root) else []
            else:
                # Docs and scripts can express paths from their own directory or a project ancestor.
                locations = [_norm(base / raw) for base in file.parents]
            for path in locations:
                for candidate in (path, *path.parents):
                    if candidate in candidates:
                        referenced.setdefault(candidate, file)
    return referenced


def _destination_conflict(root: Path, path: Path) -> bool:
    for exact in (*reversed(path.parents), path):
        parent = root / exact.parent
        if exact == Path(".") or not parent.is_dir():
            continue
        matches = {entry.name for entry in parent.iterdir() if entry.name.casefold() == exact.name.casefold()}
        if matches and (exact == path or matches != {exact.name} or (root / exact).is_symlink()
                        or not (root / exact).is_dir()):
            return True
    return False


def _relocated(path: Path, moves: dict[Path, Path]) -> Path:
    for directory in (path, *path.parents):
        if directory in moves:
            return moves[directory] / path.relative_to(directory)
    return path


def _plan_moves(root: Path, owners: dict[Path, set[Path]], approved: set[Path],
                pins: dict[Path, str], assets: list[tuple[Path, Path, dict]]) -> dict[Path, Path]:
    try:
        order = list(TopologicalSorter(owners).static_order())
    except CycleError:
        pins.update({module: "local module graph contains a cycle" for module in approved - pins.keys()})
        return {}
    while True:
        moves: dict[Path, Path] = {}
        for module in order:
            if module not in approved or module in pins:
                continue
            owner, = owners[module]
            relative = Path("modules") / module.name
            destination = moves.get(owner, owner) / relative
            if destination == module:
                continue
            if (_destination_conflict(root, owner / relative)
                    or any(str(destination).casefold() == str(p).casefold() for p in moves.values())):
                pins[module] = "destination collision"
                continue
            moves[module] = destination
        if not moves:
            return moves

        changed = False
        for file, owner, asset in assets:
            target = _norm(owner / asset["path"])
            new_owner = _relocated(owner, moves)
            new_target = _relocated(target, moves)
            safe = new_target == _norm(new_owner / asset["path"])
            if owner != new_owner:
                # A file read preserves its result when its operand follows the bundle.
                safe = (safe and asset["read"] and target.is_relative_to(owner)
                        and (root / target).is_file() and (root / target).resolve() == root / target)
            if asset["read"] and target.name.endswith((*_CONFIG, *_TEST)):
                pins.update({module: f"configuration read as an asset at {file}:{asset['line']}" for module in moves})
                return {}
            if (asset.get("template") and (root / target).is_file()
                    and _TEMPLATE_IO.search((root / target).read_bytes())):
                pins.update({module: f"unverified template path at {file}:{asset['line']}" for module in moves})
                return {}
            affected = {module for module, dest in moves.items()
                        if owner.is_relative_to(module) or target.is_relative_to(module)
                        or module.is_relative_to(target) or dest.is_relative_to(target)}
            if not safe or ((root / target).is_dir() and affected):
                for module in affected:
                    pins[module] = f"unverified asset path at {file}:{asset['line']}"
                    changed = True
        if not changed:
            return moves


def _source_literal(source: str, file: Path) -> bytes:
    if not file.name.endswith(".json"):
        source = source.replace("${", "$${").replace("%{", "%%{")
    return json.dumps(source, ensure_ascii=False).encode()


def _changes(root: Path, docs: list[dict], references: list[Reference], moves: dict[Path, Path]):
    replacements: dict[Path, list[tuple[int, int, bytes]]] = {}
    for ref in references:
        owner = _relocated(ref.owner, moves)
        target = _relocated(ref.target, moves)
        if owner == ref.owner and target == ref.target:
            continue
        relative = Path(os.path.relpath(target, owner)).as_posix()
        if relative == "..":
            relative = "../"
        elif not relative.startswith("../"):
            relative = "./" + relative
        replacements.setdefault(ref.file, []).append((ref.start, ref.end, _source_literal(relative, ref.file)))

    originals, revised = {}, {}
    for doc in docs:
        file = Path(doc["path"])
        path = root / file
        if path.resolve() != path or not path.is_file():
            raise ValueError(f"Terraform file changed during scan: {file}")
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != doc["hash"]:
            raise ValueError(f"Terraform file changed during scan: {file}")
        if file not in replacements:
            continue
        updated = raw
        limit = len(raw)
        for start, end, literal in sorted(replacements[file], reverse=True):
            if not (0 <= start < end <= limit and raw[start:start + 1] == raw[end - 1:end] == b'"'):
                raise ValueError(f"Terraform source is not a replaceable quoted string: {file}")
            updated = updated[:start] + literal + updated[end:]
            limit = start
        if updated != raw:
            originals[file] = raw
            revised[file] = updated
    return originals, revised


def _replace(path: Path, content: bytes):
    mode = stat.S_IMODE(path.stat().st_mode)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".fractal-", delete=False) as staged:
        temporary = Path(staged.name)
        try:
            staged.write(content)
            staged.close()
            temporary.chmod(mode)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def _apply(root: Path, orig: dict[Path, bytes], revised: dict[Path, bytes], moves: dict[Path, Path]):
    edited, moved, created = [], [], []
    try:
        for file, content in revised.items():
            _replace(root / file, content)
            edited.append(file)
        for source, target in moves.items():
            if _destination_conflict(root, target) or (root / source).resolve() != root / source:
                raise ValueError(f"Terraform move paths changed during application: {source} -> {target}")
            dest = root / target
            missing = [parent for parent in dest.parents if not parent.exists()]
            for parent in reversed(missing):
                parent.mkdir()
                created.append(parent)
            (root / source).rename(dest)
            moved.append((root / source, dest))
    except (OSError, ValueError):
        for source, dest in reversed(moved):
            for directory in reversed(created):
                if directory.is_relative_to(dest) and directory.exists():
                    directory.rmdir()
            dest.rename(source)
        for directory in reversed(created):
            if directory.exists():
                directory.rmdir()
        for file in edited:
            _replace(root / file, orig[file])
        raise


def run(root: Path, directory: Path, allow_move: list[str], apply: bool, recommend: bool = False) -> dict:
    root = root.resolve()
    scope = (root / directory).resolve()
    if not scope.is_relative_to(root) or not scope.is_dir() or _norm(root / directory) != scope:
        raise ValueError("Terraform scan directory must be a real directory inside the checkout")
    scope = scope.relative_to(root)
    approved = set()
    for name in allow_move:
        module = Path(name)
        if module.is_absolute() or not module.is_relative_to(scope) or ".." in module.parts:
            raise ValueError(f"--allow-move must name a checkout-relative module inside {scope}: {name}")
        approved.add(module)

    modules, links, markers = set(), set(), set()
    configurations, texts, unindexed = [], [], []
    for parent, dirs, files in _walk(root):
        if any(_root_marker(name) for name in (*dirs, *files)):
            markers.add(parent)
        for name in sorted((*dirs, *files)):
            if name in _EXCLUDED:
                continue
            path = parent / name
            if (root / path).is_symlink():
                links.add(path)
            elif name in dirs:
                continue
            elif name.startswith((".", "~")):
                continue
            elif name.endswith((*_CONFIG, *_TEST)):
                if not (root / path).is_file():
                    unindexed.append(path)
                    continue
                configurations.append(path)
                if name.endswith(_CONFIG):
                    modules.add(parent)
            elif name.endswith((".tfmock.hcl", ".tfmock.json")):
                unindexed.append(path)
            elif approved and path.suffix in _TEXT and (root / path).is_file():
                texts.append(path)

    scoped = {module for module in modules if module.is_relative_to(scope)}
    if not scoped:
        raise ValueError(f"no Terraform modules under {scope}")
    if missing := approved - scoped:
        raise ValueError("--allow-move is not a module: " + ", ".join(map(str, sorted(missing))))
    docs = _scan(root, configurations, recommend)
    diagnostics = []

    def warn(file: Path, line: int, reason: str):
        diagnostics.append({"file": file.as_posix(), "line": line, "reason": reason})

    for file in unindexed:
        warn(file, 1, "unsupported Terraform file is not indexed")
    for path in sorted(links):
        if path.name.endswith((*_CONFIG, *_TEST)):
            warn(path, 1, "symbolic Terraform file is not indexed")

    owners: dict[Path, set[Path]] = {module: set() for module in sorted(modules)}
    references: list[Reference] = []
    assets: list[tuple[Path, Path, dict]] = []
    for doc in docs:
        file = Path(doc["path"])
        owner = _test_owner(file, modules) if doc["test"] else file.parent
        if doc.get("root"):
            markers.add(file.parent)
        for issue in doc.get("issues", []):
            warn(file, issue["line"], issue["reason"])
        if owner is not None:
            assets.extend((file, owner, asset) for asset in doc.get("assets", []))
        for call in doc.get("calls", []):
            # Terraform accepts Windows-style separators in local module sources on every platform.
            source = call["source"].replace("\\", "/")
            if not source.startswith(("./", "../")) and source not in {".", ".."}:
                package = source.split("::", 1)[-1]
                if package.startswith(("/", "~", "file:", "./", "../")) or re.match(r"^[A-Za-z]:[\\/]", package):
                    warn(file, call["line"], "unsupported absolute or packaged local module source")
                continue
            if owner is None:
                warn(file, call["line"], "cannot locate root for local Terraform test module source")
                continue
            target = _norm(owner / source)
            if target not in modules or (root / owner / source).resolve() != root / target:
                reason = "local module source does not resolve to an indexed directory"
                warn(file, call["line"], reason if recommend else f"{reason}: {source}")
                continue
            references.append(Reference(file, owner, target, call["label"], call["line"],
                                        call["start"], call["end"], doc["test"]))
            if not doc["test"]:
                owners[target].add(owner)

    documented = _text_references(root, texts, approved)
    symlinks = [(path, (root / path).resolve()) for path in sorted(links)] if approved else []
    pins = {}
    for module in sorted(scoped):
        consumers = owners[module]
        if module in markers or module == Path("."):
            pins[module] = "deployment root or local state/configuration present"
        elif not consumers:
            pins[module] = "entry point or no known production caller"
        elif len(consumers) > 1:
            pins[module] = "multiple production callers"
        elif module not in approved:
            pins[module] = "not approved as private"
        elif module in documented:
            pins[module] = f"path referenced by {documented[module]}"
        elif not consumers <= scoped:
            pins[module] = "owner outside scan directory"
        elif any(child != module and child.is_relative_to(module) for child in modules | markers):
            pins[module] = "directory contains another module or deployment files"
        elif any(path.is_relative_to(module) or target.is_relative_to(root / module)
                 or (root / module).is_relative_to(target) for path, target in symlinks):
            pins[module] = "directory contains or is referenced by a symbolic link"
        elif diagnostics:
            pins[module] = "unverified Terraform reference; see diagnostics"

    moves = _plan_moves(root, owners, approved, pins, assets)
    result = {
        "modules": [module.as_posix() for module in sorted(scoped)],
        "calls": [ref.report() for ref in references if ref.owner in scoped or ref.target in scoped],
        "moves": [{"id": src.as_posix(), "from": src.as_posix(), "to": dest.as_posix(),
                   "reason": "sole production caller"} for src, dest in moves.items()],
        "pinned": [{"id": module.as_posix(), "reason": reason} for module, reason in sorted(pins.items())],
        "diagnostics": diagnostics,
    }
    if recommend:
        from terraform_recommend import recommend_layout

        result["recommendations"] = recommend_layout(docs, scoped, links, unindexed, diagnostics)
    if apply:
        result["rewritten"] = []
        if moves:
            originals, revised = _changes(root, docs, references, moves)
            _apply(root, originals, revised, moves)
            result["rewritten"] = sorted(_relocated(file, moves).as_posix() for file in revised)
    return result
