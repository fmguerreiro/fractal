"""Contracts shared by file-language adapters."""

from __future__ import annotations

import argparse
import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Callable


@dataclass
class ScanContext:
    root: Path
    directory: Path
    files: list[str]
    snapshot: bool
    linked_files: list[str]
    args: argparse.Namespace
    manifests: dict[tuple[Path, str], Path | None] = field(default_factory=dict)


def manifest(context: ScanContext, file: str, name: str) -> Path | None:
    """Find the nearest manifest without following links or leaving the checkout."""
    directory = (context.root / file).parent
    key = directory, name
    if key not in context.manifests:
        for parent in (directory, *directory.parents):
            path = parent / name
            if path.is_symlink():
                raise ValueError(f"symbolic manifest not scanned: {path.relative_to(context.root)}")
            if path.is_file():
                context.manifests[key] = path
                break
            if parent == context.root:
                context.manifests[key] = None
                break
    return context.manifests[key]


@dataclass
class Discovery:
    roots_by_file: dict[str, str]
    edges: list[dict[str, Any]]
    diagnostics: list[dict[str, Any]]
    extra_report: Callable[[], dict[str, Any]] | None = None
    fixed: set[str] = field(default_factory=set)
    members: dict[str, list[str]] = field(default_factory=dict)


@dataclass
class Rewrite:
    context: ScanContext
    discovery: Discovery
    units: dict[str, str]
    moves: dict[str, str] = field(init=False)
    edits: dict[str, list[tuple[int, int, bytes]]] = field(default_factory=dict, init=False)

    def __post_init__(self) -> None:
        if self.discovery.members:
            self.moves = {file: str(PurePosixPath(new) / PurePosixPath(file).name)
                          for old, new in self.units.items() for file in self.discovery.members[old]}
        else:
            self.moves = self.units

    def destination(self, file: str) -> str:
        return self.moves.get(file, file)

    def replace(self, file: str, start: int, end: int, text: str | bytes) -> None:
        data = text.encode() if isinstance(text, str) else text
        self.edits.setdefault(file, []).append((start, end, data))

    def render(self, file: str, source: bytes) -> bytes:
        if file not in self.edits:
            return source
        parts = []
        offset = 0
        for start, end, data in sorted(self.edits[file]):
            if not offset <= start <= end <= len(source):
                raise ValueError(f"overlapping or invalid source edits: {file}")
            parts.extend((source[offset:start], data))
            offset = end
        parts.append(source[offset:])
        return b''.join(parts)


@dataclass
class FileRole:
    owns: bool
    eligible: bool


_NON_OWNER_DIRS = {"test", "tests", "__tests__", "stories", ".storybook", "e2e", "scripts"}
_TEST_NAMES = re.compile(r"(?:^test_|_test\.py$|^conftest\.py$|\.(?:test|spec|stories)\.)")


def is_owner(path: PurePosixPath) -> bool:
    parts = path.parts
    return not (_NON_OWNER_DIRS.intersection(parts[:-1]) or _TEST_NAMES.search(parts[-1]))


def default_private_directory(consumer: PurePosixPath) -> PurePosixPath:
    stem = consumer.name.rsplit(".", 1)[0]
    if stem in ("__init__", "__main__"):
        return consumer.parent
    name = stem[:1].lower() + stem[1:]
    return consumer.parent / name


def _default_classify(path: PurePosixPath) -> FileRole:
    return FileRole(owns=True, eligible=False)


@dataclass
class Language:
    name: str
    extensions: tuple[str, ...]
    discover: Callable[[ScanContext], Discovery]
    classify: Callable[[PurePosixPath], FileRole] = _default_classify
    private_directory: Callable[[PurePosixPath], PurePosixPath] = default_private_directory
    infer: Callable[[str, list[dict[str, Any]]], tuple[dict[str, Any], dict[str, Any]]] | None = None
    apply: Callable[[dict[str, Any], Path, Path], dict[str, Any]] | None = None
    apply_extensions: tuple[str, ...] = ()
    rewrite: Callable[[Rewrite], None] | None = None
    manifests: tuple[str, ...] = ()
