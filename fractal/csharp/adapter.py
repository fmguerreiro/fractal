"""Discover C# namespace and using declarations."""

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


_TYPES = {"class_declaration", "struct_declaration", "interface_declaration",
          "record_declaration", "enum_declaration", "delegate_declaration"}


def classify(path: PurePosixPath) -> FileRole:
    directories = (part.lower() for part in path.parts[:-1])
    test_directory = any(part in {"test", "tests", "spec", "specs"}
                         or part.endswith((".test", ".tests")) for part in directories)
    owned = (is_owner(path) and not test_directory
             and not path.stem.endswith(("Test", "Tests", "Spec", "Specs")))
    return FileRole(owns=owned, eligible=owned)


def _name(node: Node) -> str:
    if node.type == "identifier":
        return (node.text or b"").decode("utf-8").removeprefix("@")
    if node.type == "qualified_name":
        return ".".join(_name(child) for child in node.named_children)
    if node.type == "alias_qualified_name":
        children = node.named_children
        if len(children) == 2 and _name(children[0]) == "global":
            return _name(children[1])
    raise ValueError("unsupported C# qualified name")


def parse(file: str, node: Node) -> PackageSource:
    del file
    namespaces: set[str] = set()
    symbols: set[str] = set()
    references: list[Reference] = []

    def visit(container: Node, namespace: str) -> None:
        for child in container.named_children:
            if child.type in {"namespace_declaration", "file_scoped_namespace_declaration"}:
                name = child.child_by_field_name("name")
                if name is None:
                    raise ValueError("missing C# namespace name")
                full_name = ".".join(part for part in (namespace, _name(name)) if part)
                body = child.child_by_field_name("body")
                contents = body if body is not None else child
                if not any(part.type in {"namespace_declaration", "file_scoped_namespace_declaration"}
                           for part in contents.named_children):
                    namespaces.add(full_name)
                visit(contents, full_name)
            elif child.type == "global_statement":
                namespaces.add("")
            elif child.type in _TYPES:
                namespaces.add(namespace)
                name = child.child_by_field_name("name")
                if name is not None:
                    symbols.add(_name(name))
            elif child.type == "using_directive":
                alias = child.child_by_field_name("name")
                targets = [part for part in child.named_children if part != alias and part.type != "comment"]
                if len(targets) != 1:
                    raise ValueError("unsupported C# using directive")
                static = any(part.type == "static" for part in child.children)
                kind = "symbol" if static else "either" if alias is not None else "package"
                absolute = (targets[0].text or b"").decode("utf-8").startswith("global::")
                references.append(Reference(_name(targets[0]), child.start_point.row + 1,
                                            kind, "" if absolute else namespace))

    visit(node, "")
    if len(namespaces) > 1:
        raise ValueError("C# file declares types in multiple namespaces")
    name = next(iter(namespaces), "")
    return PackageSource(name=name, references=references, symbols=symbols, fixed=not name)


def rewrite(plan: Rewrite) -> None:
    relocate(plan, "csharp", parse)


LANGUAGE = Language(name="csharp", extensions=(".cs",),
                    discover=partial(discover, "csharp", parse, classify), classify=classify,
                    rewrite=rewrite)
