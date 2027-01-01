"""Discover and relocate explicitly declared Haskell modules."""

from __future__ import annotations

import re
from dataclasses import replace
from pathlib import PurePosixPath

from fractal.language import Discovery, FileRole, Language, Rewrite, ScanContext, is_owner
from fractal.treesitter import sources, walk

_MODULE = re.compile(r"[A-Z][A-Za-z0-9_']*(?:\.[A-Z][A-Za-z0-9_']*)*\Z")


def classify(path: PurePosixPath) -> FileRole:
    owned = is_owner(path) and not path.stem.endswith(("Test", "Spec"))
    return FileRole(owns=owned, eligible=owned)


def _private_directory(consumer: PurePosixPath) -> PurePosixPath:
    return consumer.parent / consumer.stem


def _text(source, node):
    return source[node.start_byte:node.end_byte].decode("utf-8")


def _base(file: str, name: str) -> PurePosixPath:
    path = PurePosixPath(file)
    suffix = (*name.split(".")[:-1], name.split(".")[-1] + ".hs")
    if tuple(path.parts[-len(suffix):]) != suffix:
        raise ValueError(f"Haskell module {name} does not match its path: {file}")
    return PurePosixPath(*path.parts[:-len(suffix)])


def _name(file: str, base: PurePosixPath) -> str:
    try:
        path = PurePosixPath(file).relative_to(base).with_suffix("")
    except ValueError as error:
        raise ValueError(f"Haskell module moved outside its source root: {file}") from error
    name = ".".join(path.parts)
    if not _MODULE.fullmatch(name):
        raise ValueError(f"invalid Haskell module path: {file}")
    return name


def _parse(context: ScanContext):
    diagnostics = []
    parsed = {}
    names = {}
    source_context = replace(context, files=[file for file in context.files if file.endswith(".hs")])
    for file, source, tree in sources(source_context, "haskell", diagnostics):
        try:
            if re.search(rb"(?m)^[ \t]*#", source) or re.search(
                rb"\b(?:TemplateHaskell|QuasiQuotes|CPP|PackageImports)\b", source
            ):
                raise ValueError("preprocessing, metaprogramming, and package imports are unsupported")
            header = next((node for node in tree.named_children if node.type == "header"), None)
            declaration = header.child_by_field_name("module") if header else None
            if declaration is None:
                raise ValueError("explicit Haskell module declaration required")
            name = _text(source, declaration)
            if not _MODULE.fullmatch(name):
                raise ValueError("unsupported Haskell module declaration")
            base = _base(file, name)
            if name in names:
                raise ValueError(f"ambiguous Haskell module: {name}")
            imports = []
            for node in walk(tree):
                if node.type != "import" or not node.is_named:
                    continue
                module = node.child_by_field_name("module")
                alias = node.child_by_field_name("alias")
                raw = source[node.start_byte:node.end_byte]
                if module is None or b"{-#" in raw or b'"' in raw:
                    raise ValueError("unsupported Haskell import")
                # Postpositive qualified requires language-extension-aware insertion.
                if re.search(rb"\bqualified\b", source[module.end_byte:node.end_byte]):
                    raise ValueError("postpositive qualified imports are unsupported")
                imports.append((module, alias))
            names[name] = file
            parsed[file] = source, tree, declaration, base, imports
        except ValueError as error:
            diagnostics.append({"file": file, "line": 1, "reason": str(error)})
    return parsed, names, diagnostics


def discover(context: ScanContext) -> Discovery:
    root = context.directory.relative_to(context.root).as_posix()
    roots = dict.fromkeys((file for file in context.files if file.endswith(".hs")), root)
    parsed, names, diagnostics = _parse(context)
    edges = []
    for file, (source, _, _, _, imports) in parsed.items():
        for module, _ in imports:
            target = names.get(_text(source, module))
            if target and target != file:
                edges.append({"from": file, "to": target, "rewriteable": True})
    return Discovery(roots, edges, diagnostics)


def rewrite(plan: Rewrite) -> None:
    if plan.moves and any(file.endswith(".cabal") for file in plan.context.files):
        raise ValueError("cannot move Haskell modules with Cabal manifests")
    parsed, names, diagnostics = _parse(plan.context)
    if diagnostics:
        raise ValueError(f"cannot rewrite Haskell sources: {diagnostics[0]}")
    new_names = {file: _name(plan.destination(file), base)
                 for file, (_, _, _, base, _) in parsed.items()}
    destinations = set(new_names.values())
    if len(destinations) != len(new_names):
        raise ValueError("ambiguous Haskell modules after move")
    for file, (source, tree, declaration, _, imports) in parsed.items():
        old_name = _text(source, declaration)
        if old_name != new_names[file]:
            plan.replace(file, declaration.start_byte, declaration.end_byte, new_names[file])
        for module, alias in imports:
            old = _text(source, module)
            qualifier = _text(source, alias) if alias is not None else old
            if old_name != new_names[file] and qualifier in (old_name, new_names[file]):
                raise ValueError(f"Haskell import qualifier conflicts with module name: {qualifier}")
            target = names.get(old)
            if target is None:
                if old in destinations and old not in names:
                    raise ValueError(f"moved Haskell module shadows external import: {old}")
                continue
            if old == new_names[target]:
                continue
            replacement = new_names[target]
            if alias is None:
                replacement += " as " + old
            plan.replace(file, module.start_byte, module.end_byte, replacement)
        if old_name != new_names[file]:
            for node in walk(tree):
                if node.type == "qualified":
                    module = node.child_by_field_name("module")
                    if module is not None and _text(source, module) == old_name + ".":
                        plan.replace(file, module.start_byte, module.end_byte, new_names[file] + ".")
                elif node.type == "module_export":
                    module = next((child for child in node.named_children if child.type == "module"), None)
                    if module is not None and _text(source, module) == old_name:
                        plan.replace(file, module.start_byte, module.end_byte, new_names[file])


LANGUAGE = Language(name="haskell", extensions=(".hs", ".cabal"), discover=discover,
                    classify=classify, private_directory=_private_directory, rewrite=rewrite)
