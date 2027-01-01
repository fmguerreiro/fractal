"""Discover and relocate statically imported Gleam modules."""

from __future__ import annotations

import re
from pathlib import PurePosixPath

from fractal.language import Discovery, FileRole, Language, Rewrite, ScanContext, is_owner

_NAME = rb"[a-z][a-z0-9_]*(?:/[a-z][a-z0-9_]*)*"
_IMPORT = re.compile(
    rb"\bimport[ \t]+(?P<name>" + _NAME
    + rb")(?:[ \t]*\.\{(?P<items>[^{}]*)\})?"
    + rb"(?:[ \t]+as[ \t]+(?P<alias>[a-z_][a-z0-9_]*))?"
)
_LINE_END = re.compile(rb"[ \t]*(?:\r?\n|$)")


def classify(path: PurePosixPath) -> FileRole:
    owned = is_owner(path) and not path.name.endswith("_test.gleam")
    return FileRole(owns=owned, eligible=owned)


def _root(file: str, context: ScanContext) -> PurePosixPath:
    path = PurePosixPath(file)
    for index, part in enumerate(path.parts[:-1]):
        if part in {"src", "test", "tests"}:
            return PurePosixPath(*path.parts[:index + 1])
    return PurePosixPath(context.directory.relative_to(context.root).as_posix())


def _name(file: str, root: PurePosixPath) -> str:
    try:
        name = PurePosixPath(file).relative_to(root).with_suffix("").as_posix()
    except ValueError as error:
        raise ValueError(f"Gleam module moved outside its source root: {file}") from error
    if not re.fullmatch(_NAME, name.encode()):
        raise ValueError(f"invalid Gleam module path: {file}")
    return name


def _imports(source: bytes):
    # Mask comments and strings without changing byte offsets. Gleam has line comments.
    masked = bytearray(source)
    i = 0
    while i < len(source):
        if source[i:i + 2] == b"//":
            end = source.find(b"\n", i)
            end = len(source) if end < 0 else end
            masked[i:end] = b" " * (end - i)
            i = end
        elif source[i] == 34:
            start = i
            i += 1
            while i < len(source) and source[i] != 34:
                i += 2 if source[i] == 92 else 1
            if i >= len(source):
                raise ValueError("unterminated Gleam string")
            i += 1
            for j in range(start, i):
                if masked[j] != 10:
                    masked[j] = 32
        else:
            i += 1
    text = bytes(masked)
    if re.search(rb"@external\b", text):
        raise ValueError("Gleam external bindings are unsupported")
    for token in re.finditer(rb"\bimport\b", text):
        match = _IMPORT.match(text, token.start())
        if not match:
            raise ValueError("unsupported Gleam import")
        end = match.end()
        # Reject malformed names and unexpected syntax following the module or alias.
        if not _LINE_END.match(text, end):
            raise ValueError("unsupported Gleam import syntax")
        items = match.group("items")
        if items is not None and not re.fullmatch(
            rb"[ \t\r\n]*(?:(?:type[ \t]+)?[A-Za-z][A-Za-z0-9_]*(?:[ \t]+as[ \t]+[A-Za-z_][A-Za-z0-9_]*)?[ \t\r\n]*(?:,[ \t\r\n]*|$))*",
            items,
        ):
            raise ValueError("unsupported Gleam unqualified import")
        yield match


def _index(context: ScanContext):
    names: dict[str, str] = {}
    roots = {}
    for file in context.files:
        root = _root(file, context)
        name = _name(file, root)
        if name in names:
            raise ValueError(f"ambiguous Gleam module: {name}")
        names[name] = file
        roots[file] = root
    return names, roots


def discover(context: ScanContext) -> Discovery:
    root = context.directory.relative_to(context.root).as_posix()
    roots = dict.fromkeys(context.files, root)
    edges = []
    diagnostics = []
    try:
        names, _ = _index(context)
    except ValueError as error:
        return Discovery(roots, [], [{"file": context.files[0], "line": 1, "reason": str(error)}])
    for file in context.files:
        try:
            for match in _imports((context.root / file).read_bytes()):
                name = match.group("name").decode()
                target = names.get(name)
                if target and target != file:
                    edges.append({"from": file, "to": target, "rewriteable": True})
        except ValueError as error:
            diagnostics.append({"file": file, "line": 1, "reason": str(error)})
    return Discovery(roots, edges, diagnostics)


def rewrite(plan: Rewrite) -> None:
    context = plan.context
    names, roots = _index(context)
    new_names = {file: _name(plan.destination(file), roots[file]) for file in context.files}
    destinations = set(new_names.values())
    if len(destinations) != len(new_names):
        raise ValueError("ambiguous Gleam modules after move")
    for file in context.files:
        source = (context.root / file).read_bytes()
        for match in _imports(source):
            old = match.group("name").decode()
            target = names.get(old)
            if target is None:
                if old in destinations and old not in names:
                    raise ValueError(f"moved Gleam module shadows external import: {old}")
                continue
            if old == new_names[target]:
                continue
            plan.replace(file, match.start("name"), match.end("name"), new_names[target])
            if (match.group("alias") is None
                    and old.rsplit("/", 1)[-1] != new_names[target].rsplit("/", 1)[-1]):
                plan.replace(file, match.end(), match.end(), " as " + old.rsplit("/", 1)[-1])


LANGUAGE = Language(name="gleam", extensions=(".gleam",), discover=discover,
                    classify=classify, rewrite=rewrite, manifests=("gleam.toml",))
