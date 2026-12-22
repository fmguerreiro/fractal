"""Rewrite Terraform module sources and move directories, undoing everything on failure."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
from pathlib import Path

from fractal.terraform.placement import destination_conflict, relocated
from fractal.terraform.scan import Reference


def _source_literal(source: str, file: Path) -> bytes:
    if not file.name.endswith(".json"):
        source = source.replace("${", "$${").replace("%{", "%%{")
    return json.dumps(source, ensure_ascii=False).encode()


def revise_sources(root: Path, docs: list[dict], references: list[Reference], moves: dict[Path, Path]):
    replacements: dict[Path, list[tuple[int, int, bytes]]] = {}
    for ref in references:
        owner = relocated(ref.owner, moves)
        target = relocated(ref.target, moves)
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


def apply(root: Path, orig: dict[Path, bytes], revised: dict[Path, bytes], moves: dict[Path, Path]):
    edited, moved, created = [], [], []
    try:
        for file, content in revised.items():
            _replace(root / file, content)
            edited.append(file)
        for source, target in moves.items():
            if destination_conflict(root, target) or (root / source).resolve() != root / source:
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
