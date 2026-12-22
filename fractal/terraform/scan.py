"""Find Terraform modules, the local calls between them, and the files they read."""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

CONFIG_SUFFIXES = (".tf", ".tf.json")
TEST_SUFFIXES = (".tftest.hcl", ".tftest.json")
MOCK_SUFFIXES = (".tfmock.hcl", ".tfmock.json")
_SYNTAX = Path(__file__).resolve().with_name("syntax")
_EXCLUDED = {".git", ".terraform", ".worktrees", "node_modules", ".venv", "__pycache__"}
_TEXT = {".md", ".rst", ".adoc", ".txt", ".yaml", ".yml", ".sh", ".toml"}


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


def norm(path: Path) -> Path:
    return Path(os.path.normpath(path))


def _root_marker(name: str) -> bool:
    return name == ".terraform" or name == ".terraform.tfstate.lock.info" or name.endswith(
        (".tfvars", ".tfvars.json", ".tfstate", ".tfstate.backup")
    )


def parse(root: Path, paths: list[Path], evidence: bool = False) -> list[dict]:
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


@dataclass
class Inventory:
    modules: set[Path] = field(default_factory=set)
    links: set[Path] = field(default_factory=set)
    markers: set[Path] = field(default_factory=set)  # Directories holding a deployment root or its local state.
    configurations: list[Path] = field(default_factory=list)
    texts: list[Path] = field(default_factory=list)
    unindexed: list[Path] = field(default_factory=list)


@dataclass
class Calls:
    owners: dict[Path, set[Path]]  # Production callers of each module.
    references: list[Reference] = field(default_factory=list)
    assets: list[tuple[Path, Path, dict]] = field(default_factory=list)
    diagnostics: list[dict] = field(default_factory=list)

    def warn(self, file: Path, line: int, reason: str) -> None:
        self.diagnostics.append({"file": file.as_posix(), "line": line, "reason": reason})


def take_inventory(root: Path, include_texts: bool) -> Inventory:
    found = Inventory()
    for parent, dirs, files in _walk(root):
        if any(_root_marker(name) for name in (*dirs, *files)):
            found.markers.add(parent)
        for name in sorted((*dirs, *files)):
            if name in _EXCLUDED:
                continue
            path = parent / name
            if (root / path).is_symlink():
                found.links.add(path)
            elif name in dirs or name.startswith((".", "~")):
                continue
            elif name.endswith((*CONFIG_SUFFIXES, *TEST_SUFFIXES)):
                if not (root / path).is_file():
                    found.unindexed.append(path)
                    continue
                found.configurations.append(path)
                if name.endswith(CONFIG_SUFFIXES):
                    found.modules.add(parent)
            elif name.endswith(MOCK_SUFFIXES):
                found.unindexed.append(path)
            elif include_texts and path.suffix in _TEXT and (root / path).is_file():
                found.texts.append(path)
    return found


def resolve_calls(root: Path, inventory: Inventory, docs: list[dict], show_sources: bool) -> Calls:
    """Link module calls to indexed directories, and mark deployment roots the parser found."""
    modules = inventory.modules
    calls = Calls({module: set() for module in sorted(modules)})
    for file in inventory.unindexed:
        calls.warn(file, 1, "unsupported Terraform file is not indexed")
    for path in sorted(inventory.links):
        if path.name.endswith((*CONFIG_SUFFIXES, *TEST_SUFFIXES)):
            calls.warn(path, 1, "symbolic Terraform file is not indexed")

    for doc in docs:
        file = Path(doc["path"])
        owner = _test_owner(file, modules) if doc["test"] else file.parent
        if doc.get("root"):
            inventory.markers.add(file.parent)
        for issue in doc.get("issues", []):
            calls.warn(file, issue["line"], issue["reason"])
        if owner is not None:
            calls.assets.extend((file, owner, asset) for asset in doc.get("assets", []))
        for call in doc.get("calls", []):
            # Terraform accepts Windows-style separators in local module sources on every platform.
            source = call["source"].replace("\\", "/")
            if not source.startswith(("./", "../")) and source not in {".", ".."}:
                package = source.split("::", 1)[-1]
                if package.startswith(("/", "~", "file:", "./", "../")) or re.match(r"^[A-Za-z]:[\\/]", package):
                    calls.warn(file, call["line"], "unsupported absolute or packaged local module source")
                continue
            if owner is None:
                calls.warn(file, call["line"], "cannot locate root for local Terraform test module source")
                continue
            target = norm(owner / source)
            if target not in modules or (root / owner / source).resolve() != root / target:
                reason = "local module source does not resolve to an indexed directory"
                calls.warn(file, call["line"], f"{reason}: {source}" if show_sources else reason)
                continue
            calls.references.append(Reference(file, owner, target, call["label"], call["line"],
                                              call["start"], call["end"], doc["test"]))
            if not doc["test"]:
                calls.owners[target].add(owner)
    return calls
