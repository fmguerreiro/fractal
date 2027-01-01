"""List source files under a directory without leaving the checkout."""

from __future__ import annotations

import os
from pathlib import Path

EXCLUDED_DIRS = {".git", ".venv", "venv", "node_modules", ".next", ".turbo", ".worktrees",
             "__pycache__", "build", "dist", "coverage", ".mypy_cache", ".ruff_cache",
             ".pytest_cache", ".terraform", ".direnv", ".hypothesis"}


def _linked_target(root: Path, path: Path) -> Path | None:
    try:
        target = path.resolve()
    except RuntimeError:
        return None  # Python versions before 3.13 raise for symlink loops.
    if target.is_relative_to(root) and not any(part.lower() in EXCLUDED_DIRS for part in target.relative_to(root).parts):
        return target
    return None


def list_sources(root: Path, directory: Path, suffixes: tuple[str, ...], *,
               follow_links: bool = False, filenames: tuple[str, ...] = (),
               check_excluded: bool = False) -> tuple[list[str], list[dict], list[str]]:
    def fail(error: OSError):
        raise error

    files = []
    diagnostics = []
    linked_files = set()
    walked = set()
    pending = [directory]
    compound_suffixes = tuple(suffix for suffix in suffixes if suffix.count(".") > 1)
    def matches(name: str) -> bool:
        return Path(name).suffix in suffixes or name.endswith(compound_suffixes)

    excluded = EXCLUDED_DIRS - {"build", "dist", "coverage", "venv"} if check_excluded else EXCLUDED_DIRS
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
            dirs[:] = sorted(set(dirs) - excluded)
            for name in [*dirs, *(name for name in sorted(names) if name in filenames or matches(name))]:
                path = base / name
                relative = path.relative_to(root).as_posix()
                if path.is_symlink():
                    target = _linked_target(root, path) if follow_links else None
                    if target is not None and target.is_dir():
                        pending.append(target)
                    elif target is not None and matches(target.name) and target.is_file():
                        linked_files.add(target.relative_to(root).as_posix())
                    else:
                        diagnostics.append({"file": relative, "line": 1, "reason": "symbolic path not scanned"})
                elif name not in dirs and path.is_file():
                    if check_excluded and EXCLUDED_DIRS.intersection(path.relative_to(root).parts[:-1]):
                        raise ValueError(f"excluded directory contains a source or manifest: {relative}")
                    if start == directory:
                        files.append(relative)
                    else:
                        linked_files.add(relative)
    return sorted(files), diagnostics, sorted(linked_files.difference(files))
