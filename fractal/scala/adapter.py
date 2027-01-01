"""Discover Scala package and symbol dependencies without changing their identities."""
from __future__ import annotations

import re
from pathlib import PurePosixPath

from fractal.language import Discovery, FileRole, Language, Rewrite, ScanContext, is_owner
from fractal.treesitter import sources, walk


def classify(path: PurePosixPath) -> FileRole:
    owned = is_owner(path) and not path.stem.endswith(('Test', 'Tests', 'Spec', 'Specs'))
    return FileRole(owned, owned)


def _text(node):
    return (node.text or b'').decode('utf-8')


def _parse(tree):
    packages = [n for n in tree.named_children if n.type == 'package_clause']
    if len(packages) != 1 or packages[0].child_by_field_name('body') is not None:
        raise ValueError('Scala source requires one unbraced package declaration')
    package = _text(packages[0].child_by_field_name('name'))
    if not re.fullmatch(r'[A-Za-z_][\w]*(?:\.[A-Za-z_][\w]*)*', package):
        raise ValueError('unsupported package declaration')
    if any(n.type == 'package_clause' and n != packages[0] for n in walk(tree)):
        raise ValueError('nested package declaration')
    symbols = set()
    for node in tree.named_children:
        if node.type in ('class_definition', 'object_definition', 'trait_definition', 'enum_definition', 'type_definition'):
            name = node.child_by_field_name('name')
            if name is None or not re.fullmatch(r'[A-Za-z_][\w]*', _text(name)):
                raise ValueError('unsupported Scala declaration')
            symbols.add(package + '.' + _text(name))
        elif node.type in ('package_object', 'export_declaration'):
            raise ValueError('unsupported Scala package object or export')
    imports = []
    for node in walk(tree):
        if node.type != 'import_declaration':
            continue
        children = node.named_children
        prefix = []
        for child in children:
            if child.type == 'identifier':
                prefix.append(_text(child))
            elif child.type == 'namespace_wildcard':
                imports.append(('.'.join(prefix), True))
            elif child.type == 'namespace_selectors':
                for selector in child.named_children:
                    if selector.type == 'namespace_wildcard':
                        imports.append(('.'.join(prefix), True))
                    elif selector.type == 'identifier':
                        imports.append(('.'.join(prefix + [_text(selector)]), False))
                    elif selector.type in ('arrow_renamed_identifier', 'as_renamed_identifier'):
                        name = selector.child_by_field_name('name')
                        if name is None:
                            raise ValueError('unsupported import selector')
                        imports.append(('.'.join(prefix + [_text(name)]), False))
                    else:
                        raise ValueError('unsupported import selector')
            else:
                raise ValueError('unsupported Scala import')
        if children and all(c.type == 'identifier' for c in children):
            imports.append(('.'.join(prefix), False))
    names = {_text(n) for n in walk(tree)
             if n.type in ('identifier', 'type_identifier', 'field_expression', 'stable_type_identifier')}
    scopes = package.split('.')
    qualified_imports = []
    for value, wild in imports:
        qualified_imports.append((value.removeprefix('_root_.'), wild))
        if not value.startswith('_root_.'):
            qualified_imports.extend(('.'.join(scopes[:i] + [value]), wild)
                                     for i in range(len(scopes), 0, -1))
    return package, symbols, qualified_imports, names


def _source_root(file):
    parts = PurePosixPath(file).parts
    for i in range(len(parts) - 3):
        if (parts[i] == 'src' and parts[i + 1] in ('main', 'test')
                and re.fullmatch(r'scala(?:-\d+(?:\.\d+)*)?', parts[i + 2])):
            return parts[:i + 3]
    return ()


def discover(context: ScanContext) -> Discovery:
    roots = dict.fromkeys(context.files, context.directory.relative_to(context.root).as_posix())
    result = Discovery(roots, [], [])
    analyzed = {}
    index = {}
    for file, _, tree in sources(context, 'scala', result.diagnostics, fixed=result.fixed):
        try:
            analyzed[file] = _parse(tree)
            for symbol in analyzed[file][1]:
                index.setdefault(symbol, set()).add(file)
        except ValueError as error:
            result.fixed.add(file)
            result.diagnostics.append({'file': file, 'line': 1, 'reason': str(error)})
    for name, targets in index.items():
        if len(targets) > 1:
            result.fixed.update(targets)
            result.diagnostics.append({'file': min(targets), 'line': 1, 'reason': f'ambiguous Scala symbol: {name}'})
    packages = {}
    for name, files in index.items():
        packages.setdefault(name.rpartition('.')[0], set()).update(files)

    def add_symbol(targets, value):
        while value:
            targets.update(index.get(value, ()))
            value = value.rpartition('.')[0]

    for file, (package, _, imports, names) in analyzed.items():
        targets = set()
        scopes = package.split('.')
        for name in names:
            name = name.removeprefix('_root_.')
            add_symbol(targets, name)
            for i in range(len(scopes), 0, -1):
                add_symbol(targets, '.'.join(scopes[:i] + [name]))
        for name, wild in imports:
            if wild:
                targets.update(packages.get(name, ()))
            else:
                add_symbol(targets, name)
        for target in sorted(targets - {file}):
            result.edges.append({'from': file, 'to': target, 'rewriteable': True})
    return result


def rewrite(plan: Rewrite) -> None:
    for file, destination in plan.moves.items():
        if _source_root(file) != _source_root(destination):
            raise ValueError(f'Scala relocation crosses source roots: {file}')


LANGUAGE = Language(name='scala', extensions=('.scala',), discover=discover,
                    classify=classify, rewrite=rewrite)
