"""Decide which Terraform modules can move beside their only caller."""

from __future__ import annotations

import os
import re
from graphlib import CycleError, TopologicalSorter
from pathlib import Path

from fractal.terraform.scan import CONFIG_SUFFIXES, TEST_SUFFIXES, Calls, Inventory, norm

_PATH = re.compile(rb"(?<![\w./-])/?(?:[\w.-]+/)+[\w.-]+(?:/[\w.-]+)*")
_TEMPLATE_IO = re.compile(rb"\b(?:file\w*|templatefile|abspath|pathexpand)\s*\(")


def _text_references(root: Path, files: list[Path], candidates: set[Path]) -> dict[Path, Path]:
    referenced = {}
    for file in files:
        for match in _PATH.finditer((root / file).read_bytes()):
            raw = Path(os.fsdecode(match[0].rstrip(b".")))
            if raw.is_absolute():
                locations = [raw.relative_to(root)] if raw.is_relative_to(root) else []
            else:
                # Docs and scripts can express paths from their own directory or a project ancestor.
                locations = [norm(base / raw) for base in file.parents]
            for path in locations:
                for candidate in (path, *path.parents):
                    if candidate in candidates:
                        referenced.setdefault(candidate, file)
    return referenced


def destination_conflict(root: Path, path: Path) -> bool:
    for exact in (*reversed(path.parents), path):
        parent = root / exact.parent
        if exact == Path(".") or not parent.is_dir():
            continue
        matches = {entry.name for entry in parent.iterdir() if entry.name.casefold() == exact.name.casefold()}
        if matches and (exact == path or matches != {exact.name} or (root / exact).is_symlink()
                        or not (root / exact).is_dir()):
            return True
    return False


def relocated(path: Path, moves: dict[Path, Path]) -> Path:
    for directory in (path, *path.parents):
        if directory in moves:
            return moves[directory] / path.relative_to(directory)
    return path


def plan_moves(root: Path, owners: dict[Path, set[Path]], approved: set[Path],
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
            if (destination_conflict(root, owner / relative)
                    or any(str(destination).casefold() == str(p).casefold() for p in moves.values())):
                pins[module] = "destination collision"
                continue
            moves[module] = destination
        if not moves:
            return moves

        changed = False
        for file, owner, asset in assets:
            target = norm(owner / asset["path"])
            new_owner = relocated(owner, moves)
            new_target = relocated(target, moves)
            safe = new_target == norm(new_owner / asset["path"])
            if owner != new_owner:
                # A file read preserves its result when its operand follows the bundle.
                safe = (safe and asset["read"] and target.is_relative_to(owner)
                        and (root / target).is_file() and (root / target).resolve() == root / target)
            if asset["read"] and target.name.endswith((*CONFIG_SUFFIXES, *TEST_SUFFIXES)):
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


def pin_reasons(root: Path, scoped: set[Path], approved: set[Path], inventory: Inventory, calls: Calls) -> dict[Path, str]:
    """Explain every module that must stay put whatever its destination would be."""
    documented = _text_references(root, inventory.texts, approved)
    symlinks = [(path, (root / path).resolve()) for path in sorted(inventory.links)] if approved else []
    occupied = inventory.modules | inventory.markers
    pins = {}
    for module in sorted(scoped):
        consumers = calls.owners[module]
        if module in inventory.markers or module == Path("."):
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
        elif any(child != module and child.is_relative_to(module) for child in occupied):
            pins[module] = "directory contains another module or deployment files"
        elif any(path.is_relative_to(module) or target.is_relative_to(root / module)
                 or (root / module).is_relative_to(target) for path, target in symlinks):
            pins[module] = "directory contains or is referenced by a symbolic link"
        elif calls.diagnostics:
            pins[module] = "unverified Terraform reference; see diagnostics"
    return pins
