"""Java package declarations and imports."""

from __future__ import annotations

from functools import partial
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from fractal.dotted import relocate
from fractal.language import FileRole, Language, is_owner
from fractal.packages import PackageSource, Reference, discover
from fractal.treesitter import walk

if TYPE_CHECKING:
    from tree_sitter import Node
    from fractal.language import Rewrite


_TYPES = {
    "class_declaration", "interface_declaration", "enum_declaration",
    "record_declaration", "annotation_type_declaration",
}


def classify(path: PurePosixPath) -> FileRole:
    name = path.stem
    owned = (is_owner(path) and not name.startswith("Test")
             and not name.endswith(("Test", "Tests", "IT")))
    return FileRole(owns=owned, eligible=owned)


def _qualified_name(node: Node) -> str:
    return ".".join((part.text or b"").decode("utf-8")
                    for part in walk(node) if part.type == "identifier")


def parse(file: str, node: Node) -> PackageSource:
    name = ""
    references: list[Reference] = []
    symbols: set[str] = set()
    for child in node.named_children:
        if child.type == "package_declaration":
            declaration = next((part for part in child.named_children
                                if part.type in ("identifier", "scoped_identifier")), None)
            if declaration is not None:
                name = _qualified_name(declaration)
        elif child.type == "import_declaration":
            declaration = next((part for part in child.named_children
                                if part.type in ("identifier", "scoped_identifier")), None)
            if declaration is not None:
                wildcard = any(part.type == "asterisk" for part in child.named_children)
                static = any(part.type == "static" for part in child.children)
                kind = "package" if wildcard and not static else "symbol"
                references.append(Reference(_qualified_name(declaration), child.start_point.row + 1, kind))
        elif child.type in _TYPES:
            identifier = child.child_by_field_name("name")
            if identifier is not None:
                symbols.add((identifier.text or b"").decode("utf-8"))
    return PackageSource(name, references, symbols, fixed=not name)


def rewrite(plan: Rewrite) -> None:
    relocate(plan, "java", parse)


LANGUAGE = Language(name="java", extensions=(".java",),
                    discover=partial(discover, "java", parse, classify), classify=classify,
                    rewrite=rewrite)
