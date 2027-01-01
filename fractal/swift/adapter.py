"""Discover standalone Swift module dependencies using the compiler index."""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from fractal.language import Discovery, FileRole, Language, Rewrite, ScanContext, is_owner
from fractal.swift.index import read_index
from fractal.treesitter import parser, walk

_PATH = re.compile(r'[A-Za-z0-9_./-]+\.swift\Z')
# Only syntax whose meaning is independent of its source path and build setup.
_NODES = {
    'source_file', 'class_declaration', 'class_body', 'function_declaration',
    'function_body', 'parameter', 'property_declaration', 'value_binding_pattern',
    'pattern', 'simple_identifier', 'type_identifier', 'type_annotation', 'user_type',
    'statements', 'control_transfer_statement', 'call_expression', 'call_suffix',
    'value_arguments', 'value_argument', 'value_argument_label', 'navigation_expression',
    'navigation_suffix', 'additive_expression', 'multiplicative_expression',
    'comparison_expression', 'conjunction_expression', 'disjunction_expression',
    'prefix_expression', 'integer_literal', 'real_literal', 'boolean_literal',
    'line_comment', 'multiline_comment', 'string_literal', 'line_string_literal',
    'line_str_text', 'nil_literal', 'assignment', 'directly_assignable_expression',
    'tuple_expression', 'tuple_type', 'tuple_type_item', 'optional_type', 'array_type',
    'array_literal', 'dictionary_literal', 'dictionary_literal_item',
}


@dataclass
class SwiftDiscovery(Discovery):
    occurrences: list[tuple[str, int, int, str, int]] = field(default_factory=list)


def _issue(file: str, reason: str, line: int = 1) -> dict[str, str | int]:
    return {'file': file, 'line': line, 'reason': reason}


def _boundary(root: Path) -> str | None:
    for directory, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = [name for name in dirs if not name.startswith('.') and not (Path(directory) / name).is_symlink()]
        for name in (*dirs, *files):
            if (name in ('Package.swift', 'Package.resolved', 'CMakeLists.txt', 'BUILD', 'BUILD.bazel',
                         'project.yml', 'Makefile', 'build.ninja', 'meson.build', 'Podfile', 'Cartfile')
                    or name.endswith(('.xcodeproj', '.xcworkspace', '.xcconfig'))):
                return (Path(directory) / name).relative_to(root).as_posix()
    return None


def _sources(context: ScanContext) -> tuple[dict[str, bytes], list[dict[str, str | int]]]:
    sources = {}
    diagnostics = []
    if boundary := _boundary(context.root):
        diagnostics.append(_issue(boundary, 'Swift build boundaries are not supported'))
    syntax = parser('swift')
    for file in context.files:
        if not _PATH.fullmatch(file):
            diagnostics.append(_issue(file, 'unsupported Swift source path'))
            continue
        source = (context.root / file).read_bytes()
        sources[file] = source
        root = syntax.parse(source).root_node
        if root.has_error:
            diagnostics.append(_issue(file, 'malformed Swift syntax'))
            continue
        if re.search(rb'[#@\\`]|\b(?:private|fileprivate)\b', source):
            diagnostics.append(_issue(file, 'unsupported Swift macro, attribute, path-sensitive form or access control'))
            continue
        for node in walk(root):
            if node.is_named and node.type not in _NODES:
                diagnostics.append(_issue(file, f'unsupported Swift syntax: {node.type}', node.start_point.row + 1))
                break
            if node.type == 'class_declaration' and not any(child.type == 'struct' for child in node.children):
                diagnostics.append(_issue(file, 'only Swift structs are supported', node.start_point.row + 1))
                break
    return sources, diagnostics


def _compile(sources: dict[str, bytes]):
    with tempfile.TemporaryDirectory(prefix='fractal-swift-') as temporary:
        root = Path(temporary)
        src = root / 'source'
        for name, data in sources.items():
            path = src / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        index = root / 'index'
        try:
            result = subprocess.run(['swiftc', '-emit-module', '-o', str(root / 'Fractal.swiftmodule'),
                                     '-module-cache-path', str(root / 'module-cache'),
                                     '-index-store-path', str(index), '-module-name', 'Fractal',
                                     *[str(src / name) for name in sorted(sources)]],
                                    cwd=root, capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise ValueError(f'Swift compiler unavailable: {error}') from error
        if result.returncode:
            raise ValueError('Swift compiler rejected the source module')
        return read_index(index, src, set(sources))


def discover(context: ScanContext) -> SwiftDiscovery:
    sources, diagnostics = _sources(context)
    refs, occurrences = [], []
    if not diagnostics:
        try:
            refs, occurrences = _compile(sources)
        except ValueError as error:
            diagnostics.append(_issue(next(iter(sources), '.'), str(error)))
    edges = [{'from': source, 'to': target, 'source': source, 'rewriteable': True}
             for source, target, *_ in refs if source != target]
    root = context.directory.relative_to(context.root).as_posix()
    return SwiftDiscovery({file: root for file in context.files}, edges, diagnostics,
                          occurrences=occurrences)


def rewrite(plan: Rewrite) -> None:
    sources, diagnostics = _sources(plan.context)
    if diagnostics:
        raise ValueError(diagnostics[0]['reason'])
    after_sources = {plan.destination(file): data for file, data in sources.items()}
    if len(after_sources) != len(sources):
        raise ValueError('Swift source destination collision')
    if not isinstance(plan.discovery, SwiftDiscovery):
        raise ValueError('missing Swift compiler discovery data')
    _, after = _compile(after_sources)
    expected = sorted((plan.destination(file), row, column, symbol, roles)
                      for file, row, column, symbol, roles in plan.discovery.occurrences)
    if expected != after:
        raise ValueError('Swift declaration identities changed after relocation')


def classify(path: PurePosixPath) -> FileRole:
    owned = is_owner(path) and not path.stem.endswith(('Test', 'Tests'))
    return FileRole(owns=owned, eligible=owned)


LANGUAGE = Language(name='swift', extensions=('.swift',), discover=discover,
                    classify=classify, rewrite=rewrite)
