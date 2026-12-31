"""Rewrite imports for package moves without invoking the Go toolchain."""

from __future__ import annotations

import os
import re
from pathlib import Path, PurePosixPath

from fractal.language import Rewrite
from fractal.treesitter import sources, walk


def module_name(path: Path) -> str:
    match = re.search(r'(?m)^[ \t]*module[ \t]+([^\s]+)', path.read_text(encoding="utf-8"))
    if not match:
        raise ValueError(f"missing module directive: {path}")
    return match[1].strip('"`')


def _allowed_internal(importer: str, target: str) -> bool:
    parts = target.split("/")
    for index, part in enumerate(parts):
        if part == "internal":
            parent = "/".join(parts[:index])
            if importer != parent and not importer.startswith(parent + "/"):
                return False
    return True


def rewrite(plan: Rewrite) -> None:
    # Workspaces, vendoring and multiple modules can introduce consumers that
    # the single-module discovery graph cannot see.
    root = plan.context.root
    for parent in (root, *root.parents):
        if (parent / "go.work").exists() or (parent / "go.work").is_symlink():
            raise ValueError("Go workspace rewriting is unsupported")
    modules = []
    for directory, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = [name for name in dirs if name != ".git"]
        if "vendor" in dirs:
            raise ValueError("Go vendor rewriting is unsupported")
        if "go.work" in files:
            raise ValueError("Go workspace rewriting is unsupported")
        if "go.mod" in files:
            modules.append(Path(directory) / "go.mod")
    if len(modules) != 1:
        raise ValueError("Go rewriting requires a single module")

    module_file = modules[0]
    module = module_name(module_file)
    if not re.fullmatch(r"[A-Za-z0-9._~+/-]+", module):
        raise ValueError("unsupported Go module path")
    module_root = module_file.parent

    def import_path(directory: str) -> str:
        try:
            relative = (root / directory).relative_to(module_root)
        except ValueError as error:
            raise ValueError("Go package move crosses a module boundary") from error
        return str(PurePosixPath(module) / relative.as_posix())

    mapped = {import_path(old): import_path(new) for old, new in plan.units.items()}
    for old, new in mapped.items():
        if old.split("/internal/")[:-1] != new.split("/internal/")[:-1]:
            raise ValueError(f"Go internal import visibility would change: {old}")

    diagnostics = []
    for file, source, node in sources(plan.context, "go", diagnostics):
        directory = PurePosixPath(file).parent
        importer = import_path(str(PurePosixPath(plan.destination(file)).parent))
        for child in walk(node):
            if child.type == "comment":
                comment = child.text or b""
                if re.match(rb"//go:linkname(?:\s|$)", comment):
                    raise ValueError("Go linkname directives are unsupported for package moves")
                if re.match(rb"//go:embed(?:\s|$)", comment):
                    if any(directory == PurePosixPath(path) or directory in PurePosixPath(path).parents
                           for pair in plan.units.items() for path in pair):
                        raise ValueError("Go embed directives are unsupported for affected package moves")
            if child.type != "import_spec":
                continue
            literal = child.child_by_field_name("path")
            if literal is None:
                raise ValueError("Go import path is missing")
            raw = source[literal.start_byte:literal.end_byte]
            if len(raw) < 2 or raw[:1] not in (b'"', b'`') or b"\\" in raw:
                raise ValueError("escaped Go import paths are unsupported")
            target = raw[1:-1].decode("utf-8")
            if target == "C":
                raise ValueError("cgo package rewriting is unsupported")
            new_target = mapped.get(target, target)
            if not _allowed_internal(importer, new_target):
                raise ValueError(f"Go internal import would be inaccessible: {file}: {new_target}")
            if new_target != target:
                plan.replace(file, literal.start_byte + 1, literal.end_byte - 1, new_target)
    if diagnostics:
        raise ValueError("cannot rewrite malformed Go source")
