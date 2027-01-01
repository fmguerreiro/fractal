"""Discover OCaml compilation-unit references and literal toplevel includes."""

from __future__ import annotations

import posixpath
import re
from pathlib import PurePosixPath

from fractal.inventory import list_sources
from fractal.language import Discovery, FileRole, Language, Rewrite, ScanContext, is_owner
from fractal.treesitter import parser, walk

_DIRECTIVE = re.compile(rb'^\s*#use\s+"([^"\\\r\n]+)"\s*;;\s*$', re.M)
_DIRECTIVE_START = re.compile(rb'^\s*#', re.M)
_UNIT = re.compile(r'[a-z][A-Za-z0-9_\']*\Z')


def classify(path: PurePosixPath) -> FileRole:
    owned = is_owner(path)
    return FileRole(owned, owned and path.suffix == '.ml')


def _target(file: str, path: str, files: set[str]) -> str:
    if path.startswith('/') or '\\' in path or ':' in path:
        raise ValueError(f'unsupported #use path: {path}')
    # The toplevel resolves #use relative to its working directory, assumed to be the checkout root.
    target = posixpath.normpath(path)
    if target not in files or not target.endswith('.ml'):
        raise ValueError(f'#use target not in source inventory: {path}')
    return target


def _directives(data: bytes):
    """Locate directives outside comments and strings, without interpreting OCaml."""
    mask = bytearray(data)
    i, depth = 0, 0
    while i < len(data):
        if data.startswith(b'(*', i):
            depth += 1
            mask[i:i+2] = b'  '
            i += 2
        elif depth and data.startswith(b'*)', i):
            depth -= 1
            mask[i:i+2] = b'  '
            i += 2
        elif data[i] == 34:
            mask[i] = 32
            i += 1
            while i < len(data):
                c = data[i]
                if c != 10:
                    mask[i] = 32
                i += 1
                if c == 92 and i < len(data):
                    if data[i] != 10:
                        mask[i] = 32
                    i += 1
                elif c == 34:
                    break
        elif data[i] == 123 and re.match(rb'\{[a-z_]*\|', data[i:]):
            raise ValueError('quoted strings are unsupported')
        elif depth:
            if data[i] != 10:
                mask[i] = 32
            i += 1
        elif data[i] == 39 and re.match(rb"'(?:[^'\\\n]|\\.)'", data[i:]):
            match = re.match(rb"'(?:[^'\\\n]|\\.)'", data[i:])
            assert match is not None
            mask[i:i+match.end()] = b' ' * match.end()
            i += match.end()
        else:
            i += 1
    starts = list(_DIRECTIVE_START.finditer(bytes(mask)))
    matches = list(_DIRECTIVE.finditer(data))
    matches = [m for m in matches if any(s.end() - 1 == data.find(b'#', m.start(), m.end()) for s in starts)]
    if len(matches) != len(starts):
        raise ValueError('unsupported toplevel directive')
    return matches


def discover(context: ScanContext) -> Discovery:
    files = set(context.files)
    roots = dict.fromkeys(context.files, context.directory.relative_to(context.root).as_posix())
    diagnostics = []
    edges = []
    units = {}
    for file in context.files:
        path = PurePosixPath(file)
        if not _UNIT.fullmatch(path.stem):
            diagnostics.append({'file': file, 'line': 1, 'reason': 'unsupported compilation unit name'})
        elif path.suffix == '.mli':
            diagnostics.append({'file': file, 'line': 1, 'reason': 'interface and implementation moves are unsupported'})
        else:
            units.setdefault(path.stem[0].upper() + path.stem[1:], []).append(file)
    syntax = parser('ocaml')
    for file in context.files:
        data = (context.root / file).read_bytes()
        try:
            matches = _directives(data)
            clean = bytearray(data)
            for match in matches:
                value = match.group(1).decode('utf-8')
                target = _target(file, value, files)
                edges.append({'from': file, 'to': target, 'rewriteable': True,
                              'path_kind': 'use', 'start': match.start(1),
                              'end': match.end(1), 'value': value})
                for index in range(match.start(), match.end()):
                    if clean[index] != 10:
                        clean[index] = 32
            tree = syntax.parse(bytes(clean)).root_node
            if tree.has_error:
                raise ValueError('malformed OCaml syntax')
            for node in walk(tree):
                if node.type in {'module_definition', 'module_type_definition', 'functor', 'module_parameter'}:
                    raise ValueError('local module bindings may shadow compilation units')
                if node.type != 'module_path' or (node.parent and node.parent.type == 'module_path'):
                    continue
                name = bytes(clean[node.start_byte:node.end_byte]).decode('utf-8').split('.')[0]
                candidates = [target for target in units.get(name, []) if target != file]
                if len(candidates) > 1:
                    raise ValueError(f'ambiguous compilation unit: {name}')
                if candidates:
                    edges.append({'from': file, 'to': candidates[0], 'rewriteable': True, 'unit_reference': True})
        except (ValueError, UnicodeError) as error:
            diagnostics.append({'file': file, 'line': 1, 'reason': str(error)})
    return Discovery(roots, sorted(edges, key=lambda e: (e['from'], e['to'])), diagnostics)


def rewrite(plan: Rewrite) -> None:
    discovery = plan.discovery
    if discovery.diagnostics:
        raise ValueError(str(discovery.diagnostics[0]))
    manifests, diagnostics, _ = list_sources(plan.context.root, plan.context.directory, (),
                                             filenames=('dune', 'dune-project', 'dune-workspace'))
    if diagnostics:
        raise ValueError('symbolic build configuration is unsupported')
    if manifests and any(PurePosixPath(old).parent != PurePosixPath(new).parent
                         for old, new in plan.moves.items()):
        raise ValueError('moving across directories in a Dune project is unsupported')
    for edge in discovery.edges:
        if edge.get('unit_reference') and PurePosixPath(plan.destination(edge['to'])).parent != PurePosixPath(edge['to']).parent:
            raise ValueError('moving referenced OCaml compilation units requires explicit build configuration')
    for edge in discovery.edges:
        if edge.get('path_kind') != 'use':
            continue
        target = edge['to']
        if plan.destination(target) == target:
            continue
        new = plan.destination(target)
        if new != edge['value']:
            plan.replace(edge['from'], edge['start'], edge['end'], new)


LANGUAGE = Language(name='ocaml', extensions=('.ml', '.mli'), discover=discover,
                    classify=classify, rewrite=rewrite,
                    manifests=('dune', 'dune-project', 'dune-workspace'))
