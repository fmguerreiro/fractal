"""Lazy Tree-sitter setup and syntax tree traversal."""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Iterator

if TYPE_CHECKING:
    from tree_sitter import Node, Parser


def parser(language: str) -> Parser:
    try:
        from tree_sitter import Language, Parser
        grammar = import_module(f"tree_sitter_{language}")
    except ImportError as error:
        raise ValueError(
            f"{language} scanning requires the optional Tree-sitter dependencies; "
            f"install with uv tool install 'fractal-planner[{language}] @ git+https://github.com/fmguerreiro/fractal'"
        ) from error
    return Parser(Language(grammar.language()))


def walk(node: Node) -> Iterator[Node]:
    pending = [node]
    while pending:
        current = pending.pop()
        yield current
        pending.extend(reversed(current.children))
