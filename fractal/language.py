"""Contracts shared by file-language adapters."""

from __future__ import annotations

import argparse
import re
from dataclasses import dataclass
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


@dataclass
class Discovery:
    roots_by_file: dict[str, str]
    edges: list[dict[str, Any]]
    diagnostics: list[dict[str, Any]]
    extra_report: Callable[[], dict[str, Any]] | None = None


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
