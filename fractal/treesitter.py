"""Lazy Tree-sitter setup and syntax tree traversal."""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any, Iterator

if TYPE_CHECKING:
    from tree_sitter import Node, Parser
    from fractal.language import ScanContext


def parser(language: str) -> Parser:
    try:
        from tree_sitter import Language, Parser
        module = "c_sharp" if language == "csharp" else language
        grammar = import_module(f"tree_sitter_{module}")
    except ImportError as error:
        raise ValueError(
            f"{language} scanning requires the optional Tree-sitter dependencies; "
            f"install with uv tool install 'fractal-planner[{language}] @ git+https://github.com/fmguerreiro/fractal'"
        ) from error
    entry = {"php": "language_php", "ocaml": "language_ocaml"}.get(language, "language")
    return Parser(Language(getattr(grammar, entry)()))


def sources(context: ScanContext, language: str, diagnostics: list[dict[str, Any]],
            *, fixed: set[str] | None = None) -> Iterator[tuple[str, bytes, Node]]:
    syntax = parser(language)
    for file in context.files:
        source = (context.root / file).read_bytes()
        tree = syntax.parse(source)
        root = tree.root_node
        if root.has_error:
            if fixed is not None:
                fixed.add(file)
            error = next((node for node in walk(root) if node.is_error or node.is_missing), root)
            diagnostics.append({"file": file, "line": error.start_point.row + 1,
                                "reason": f"malformed {language} syntax"})
        else:
            yield file, source, root


def walk(node: Node) -> Iterator[Node]:
    pending = [node]
    while pending:
        current = pending.pop()
        yield current
        pending.extend(reversed(current.children))
