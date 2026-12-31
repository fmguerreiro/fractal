"""Extract Kotlin packages, imports and top-level declarations."""

from __future__ import annotations

from functools import partial
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from fractal.dotted import relocate
from fractal.language import FileRole, Language, is_owner
from fractal.packages import PackageSource, Reference, discover

if TYPE_CHECKING:
    from tree_sitter import Node
    from fractal.language import Rewrite


def _identifier(node: Node) -> str:
    text = (node.text or b"").decode("utf-8")
    if text.startswith("`") and text.endswith("`"):
        text = text[1:-1]
    if "." in text:
        raise ValueError("Kotlin identifier containing a dot cannot be represented")
    return text


def _qualified(node: Node) -> str:
    return ".".join(_identifier(child) for child in node.named_children if child.type == "identifier")


def parse(file: str, node: Node) -> PackageSource:
    name = ""
    references: list[Reference] = []
    symbols: set[str] = set()
    for child in node.named_children:
        if child.type in ("package_header", "import"):
            qualified = next((part for part in child.named_children if part.type == "qualified_identifier"), None)
            if qualified is None:
                continue
            value = _qualified(qualified)
            if child.type == "package_header":
                name = value
            else:
                wildcard = any(part.type == "*" for part in child.children)
                references.append(Reference(value, child.start_point.row + 1,
                                            "package" if wildcard else "symbol"))
        elif child.type in ("class_declaration", "object_declaration", "function_declaration", "type_alias"):
            identifier = child.child_by_field_name("name")
            if identifier is None and child.type == "type_alias":
                identifier = next((part for part in child.named_children if part.type == "identifier"), None)
            if identifier is not None:
                symbols.add(_identifier(identifier))
        elif child.type == "property_declaration":
            declaration = next((part for part in child.named_children if part.type == "variable_declaration"), None)
            if declaration is not None:
                identifier = next((part for part in declaration.named_children if part.type == "identifier"), None)
                if identifier is not None:
                    symbols.add(_identifier(identifier))
    return PackageSource(name, references, symbols, fixed=not name or file.endswith(".kts"))


def classify(path: PurePosixPath) -> FileRole:
    owned = (path.suffix != ".kts" and is_owner(path)
             and not path.stem.endswith(("Test", "Tests", "Spec", "Specs")))
    return FileRole(owns=owned, eligible=owned)


def rewrite(plan: Rewrite) -> None:
    relocate(plan, "kotlin", parse)


LANGUAGE = Language(name="kotlin", extensions=(".kt", ".kts"),
                    discover=partial(discover, "kotlin", parse, classify), classify=classify,
                    rewrite=rewrite)
