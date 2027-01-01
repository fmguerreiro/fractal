"""Discover statically named Elixir modules and literal relative loads."""
from __future__ import annotations

import posixpath
import re
from pathlib import PurePosixPath

from fractal.language import Discovery, FileRole, Language, Rewrite, ScanContext, is_owner
from fractal.treesitter import sources, walk


def classify(path: PurePosixPath) -> FileRole:
    owned = is_owner(path) and not path.name.endswith('_test.exs')
    return FileRole(owned, owned and path.suffix == '.ex')


def _text(node):
    return (node.text or b'').decode('utf-8')


def _analyze(file, tree, files):
    declarations = set()
    references = []
    aliases = {}
    loads = []
    allowed_dirs = set()
    for node in walk(tree):
        if node.type != 'call' or not node.named_children:
            continue
        head = node.named_children[0]
        name = _text(head)
        if name.startswith('Elixir.Code.'):
            name = name.removeprefix('Elixir.')
        args = next((n for n in node.named_children if n.type == 'arguments'), None)
        values = args.named_children if args else []
        if name == 'defmodule':
            if not values or values[0].type != 'alias' or any(p.type == 'do_block' for p in _parents(node)):
                raise ValueError('dynamic or nested module declaration')
            declarations.add(_text(values[0]))
        elif name in ('defimpl', 'defprotocol', 'Module.create', 'Module.concat', 'Module.safe_concat',
                      'apply', 'Kernel.apply', 'require_file', 'load_file', 'compile_file'):
            raise ValueError('unsupported dynamic or generated module or file reference')
        elif name in ('alias', 'import', 'require', 'use'):
            if not values or values[0].type != 'alias':
                raise ValueError(f'unsupported {name} target')
            target = _text(values[0])
            if target in ('Code', 'Elixir.Code'):
                raise ValueError('unsupported indirect Code module reference')
            references.append((target, node.start_point.row + 1))
            if name == 'alias':
                short = target.split('.')[-1]
                if len(values) == 2 and values[1].type == 'keywords':
                    pairs = values[1].named_children
                    value = pairs[0].child_by_field_name('value') if len(pairs) == 1 else None
                    if (value is None or value.type != 'alias'
                            or _text(pairs[0].child_by_field_name('key')).strip() != 'as:'):
                        raise ValueError('unsupported alias options')
                    short = _text(value)
                    if '.' in short:
                        raise ValueError('unsupported alias name')
                elif len(values) != 1:
                    raise ValueError('unsupported alias options')
                if short == 'Code':
                    raise ValueError('shadowed Code module')
                if short in aliases and aliases[short] != target:
                    raise ValueError('ambiguous alias')
                aliases[short] = target
        elif name in ('Code.require_file', 'Code.load_file', 'Code.compile_file'):
            if len(values) != 2 or values[0].type != 'string' or _text(values[1]) != '__DIR__':
                raise ValueError('dynamic or non-relative Code file reference')
            raw = _text(values[0])
            if not re.fullmatch(r'"[A-Za-z0-9_./-]+"', raw):
                raise ValueError('unsupported Code file reference')
            path = raw[1:-1]
            if path.startswith('/'):
                raise ValueError('absolute Code file reference')
            target = posixpath.normpath(posixpath.join(posixpath.dirname(file), path))
            if target not in files:
                raise ValueError(f'unresolved local Code file reference: {path}')
            loads.append((values[0], target))
            allowed_dirs.add(values[1].start_byte)
        elif name.startswith('Code.') and name.split('.')[-1] in ('require_file', 'load_file', 'compile_file'):
            raise ValueError('unsupported Code file reference')
    for node in walk(tree):
        if node.type == 'identifier' and _text(node) in ('__DIR__', '__ENV__', '__CALLER__') and node.start_byte not in allowed_dirs:
            raise ValueError('unsupported location-dependent expression')
        if node.type == 'alias':
            name = _text(node)
            if name in ('Code', 'Elixir.Code'):
                parent = node.parent
                if parent is None or parent.type != 'dot' or parent.named_children[0] != node:
                    raise ValueError('unsupported indirect Code module reference')
            first, sep, rest = name.partition('.')
            if first in aliases:
                name = aliases[first] + (sep + rest if sep else '')
            references.append((name, node.start_point.row + 1))
    return declarations, references, loads


def _parents(node):
    node = node.parent
    while node is not None:
        yield node
        node = node.parent


def discover(context: ScanContext) -> Discovery:
    roots = dict.fromkeys(context.files, context.directory.relative_to(context.root).as_posix())
    result = Discovery(roots, [], [])
    analyzed = {}
    index = {}
    for file, _, tree in sources(context, 'elixir', result.diagnostics, fixed=result.fixed):
        try:
            analyzed[file] = _analyze(file, tree, roots)
            for name in analyzed[file][0]:
                index.setdefault(name, set()).add(file)
        except ValueError as error:
            result.diagnostics.append({'file': file, 'line': 1, 'reason': str(error)})
            result.fixed.add(file)
    for name, targets in index.items():
        if len(targets) > 1:
            result.fixed.update(targets)
            result.diagnostics.append({'file': min(targets), 'line': 1, 'reason': f'ambiguous module: {name}'})
    for file, (_, refs, loads) in analyzed.items():
        targets = set()
        for name, line in refs:
            target_name = name
            while target_name and target_name not in index:
                target_name = target_name.rpartition('.')[0]
            if target_name and len(index[target_name]) == 1:
                target = next(iter(index[target_name]))
                if target != file:
                    targets.add(target)
        result.edges.extend({'from': file, 'to': target, 'rewriteable': True} for target in sorted(targets))
        for node, target in loads:
            result.edges.append({'from': file, 'to': target, 'rewriteable': True,
                                 'literal_start': node.start_byte, 'literal_end': node.end_byte,
                                 'literal': _text(node)[1:-1]})
    return result


def rewrite(plan: Rewrite) -> None:
    for edge in plan.discovery.edges:
        if 'literal_start' not in edge:
            continue
        file, target = edge['from'], edge['to']
        if file not in plan.moves and target not in plan.moves:
            continue
        relative = posixpath.relpath(plan.destination(target), posixpath.dirname(plan.destination(file)) or '.')
        if relative != edge['literal']:
            plan.replace(file, edge['literal_start'], edge['literal_end'], f'"{relative}"')


LANGUAGE = Language(name='elixir', extensions=('.ex', '.exs'), discover=discover,
                    classify=classify, rewrite=rewrite)
