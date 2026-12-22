"""List source files under a directory without leaving the checkout."""

from __future__ import annotations

import os
from pathlib import Path

EXCLUDED_DIRS = {".git", ".venv", "venv", "node_modules", ".next", ".turbo", ".worktrees",
             "__pycache__", "build", "dist", "coverage", ".mypy_cache", ".ruff_cache",
             ".pytest_cache", ".terraform", ".direnv", ".hypothesis"}
SOURCE_SUFFIXES = {
    "typescript": (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"),
    "python": (".py", ".pyi"),
}


def _linked_target(root: Path, path: Path) -> Path | None:
    try:
        target = path.resolve()
    except RuntimeError:
        return None  # Python versions before 3.13 raise for symlink loops.
    if target.is_relative_to(root) and not any(part.lower() in EXCLUDED_DIRS for part in target.relative_to(root).parts):
        return target
    return None


def list_sources(root: Path, directory: Path, suffixes: tuple[str, ...], *,
               follow_links: bool = False) -> tuple[list[str], list[dict], list[str]]:
    def fail(error: OSError):
        raise error

    files = []
    diagnostics = []
    linked_files = set()
    walked = set()
    pending = [directory]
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
            dirs[:] = sorted(set(dirs) - EXCLUDED_DIRS)
            for name in [*dirs, *(name for name in sorted(names) if Path(name).suffix in suffixes)]:
                path = base / name
                relative = path.relative_to(root).as_posix()
                if path.is_symlink():
                    target = _linked_target(root, path) if follow_links else None
                    if target is not None and target.is_dir():
                        pending.append(target)
                    elif target is not None and target.suffix in suffixes and target.is_file():
                        linked_files.add(target.relative_to(root).as_posix())
                    else:
                        diagnostics.append({"file": relative, "line": 1, "reason": "symbolic path not scanned"})
                elif name not in dirs and path.is_file():
                    if start == directory:
                        files.append(relative)
                    else:
                        linked_files.add(relative)
    return sorted(files), diagnostics, sorted(linked_files.difference(files))
