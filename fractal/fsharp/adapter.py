"""Discover F# script loads and explicit project compilation units."""

from __future__ import annotations

import posixpath
import re
import xml.etree.ElementTree as ET
from pathlib import PurePosixPath

from fractal.language import Discovery, FileRole, Language, Rewrite, ScanContext, is_owner
from fractal.treesitter import parser, walk

_DIRECTIVE = re.compile(rb'^\s*#load\s+"([^"\\\r\n]+)"\s*(?://[^\n]*)?$', re.M)
_COMPILE = re.compile(rb'<Compile\s+Include\s*=\s*(["\'])([^"\']+)\1\s*/\s*>')


def classify(path: PurePosixPath) -> FileRole:
    owned = path.suffix != '.fsproj' and is_owner(path)
    return FileRole(owned, owned)


def _target(file: str, path: str, files: set[str]) -> str:
    path = path.replace('\\', '/')
    if path.startswith('/') or ':' in path or any(c in path for c in '*?$%'):
        raise ValueError(f'unsupported path: {path}')
    target = posixpath.normpath(posixpath.join(posixpath.dirname(file), path))
    if target not in files:
        raise ValueError(f'path not in source inventory: {path}')
    return target


def _relative(source: str, target: str, original: str) -> str:
    result = posixpath.relpath(target, posixpath.dirname(source) or '.')
    return result.replace('/', '\\') if '\\' in original else result


def discover(context: ScanContext) -> Discovery:
    files = set(context.files)
    roots = dict.fromkeys(context.files, context.directory.relative_to(context.root).as_posix())
    edges = []
    diagnostics = []
    projects = []
    names = {}
    parsed = []
    syntax = parser('fsharp')
    for file in context.files:
        data = (context.root / file).read_bytes()
        try:
            if file.endswith('.fsi'):
                raise ValueError('paired F# signatures are unsupported')
            if file.endswith('.fsproj'):
                if b'<!--' in data or b'<![' in data or b'<!DOCTYPE' in data:
                    raise ValueError('XML comments, CDATA and DTDs are unsupported')
                xml = ET.fromstring(data)
                if xml.tag != 'Project' or any('Condition' in e.attrib for e in xml.iter()):
                    raise ValueError('conditional or namespaced project is unsupported')
                for e in xml.iter():
                    if e.tag in {'Import', 'Choose', 'Target', 'ProjectReference'} or (e.tag == 'Compile' and (set(e.attrib) != {'Include'} or len(e))):
                        raise ValueError('dynamic project configuration is unsupported')
                    if e.tag == 'ItemGroup' and any(child.tag != 'Compile' for child in e):
                        raise ValueError('unsupported project item')
                matches = list(_COMPILE.finditer(data))
                elements = list(xml.iter('Compile'))
                if len(matches) != len(elements) or not matches:
                    raise ValueError('project requires explicit ordered Compile includes')
                ordered = []
                for match, element in zip(matches, elements):
                    value = match.group(2).decode('utf-8')
                    if value != element.attrib['Include']:
                        raise ValueError('unsupported XML encoding in Compile include')
                    target = _target(file, value, files)
                    if not target.endswith(('.fs', '.fsi')) or target in ordered:
                        raise ValueError('invalid or duplicate Compile include')
                    ordered.append(target)
                    edges.append({'from': file, 'to': target, 'rewriteable': True,
                                  'ownership': False, 'path_kind': 'project',
                                  'start': match.start(2), 'end': match.end(2), 'value': value})
                projects.append((file, ordered))
                continue
            tree = syntax.parse(data).root_node
            if tree.has_error:
                raise ValueError('malformed F# syntax')
            if re.search(rb'(?m)^\s*#(?!load\b)', data):
                raise ValueError('unsupported F# directive')
            if b'__SOURCE_DIRECTORY__' in data or b'__SOURCE_FILE__' in data:
                raise ValueError('source-location constants are unsupported')
            declared = False
            for node in walk(tree):
                if node.type in {'namespace', 'module_defn'}:
                    raise ValueError('nested modules and namespaces are unsupported')
                if node.type == 'fsi_directive_decl':
                    raw = data[node.start_byte:node.end_byte]
                    match = _DIRECTIVE.fullmatch(raw)
                    if not match:
                        raise ValueError('unsupported F# directive')
                    value = match.group(1).decode('utf-8')
                    target = _target(file, value, files)
                    if not target.endswith('.fsx'):
                        raise ValueError('#load target is not a script')
                    edges.append({'from': file, 'to': target, 'rewriteable': True,
                                  'path_kind': 'load', 'start': node.start_byte + match.start(1),
                                  'end': node.start_byte + match.end(1), 'value': value})
                if node.type == 'named_module':
                    name = node.child_by_field_name('name')
                    if name is not None:
                        key = data[name.start_byte:name.end_byte].decode('utf-8')
                        names.setdefault(key, []).append(file)
                        declared = True
            if not declared:
                stem = PurePosixPath(file).stem
                if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*', stem):
                    raise ValueError('unsupported implicit module name')
                names.setdefault(stem[0].upper() + stem[1:], []).append(file)
            parsed.append((file, data, tree))
        except (ValueError, UnicodeError, ET.ParseError) as error:
            diagnostics.append({'file': file, 'line': 1, 'reason': str(error)})
    module_edges = set()
    for file, data, tree in parsed:
        for node in walk(tree):
            if node.type not in {'import_decl', 'long_identifier_or_op'}:
                continue
            text = data[node.start_byte:node.end_byte].decode('utf-8')
            if node.type == 'import_decl':
                text = text.removeprefix('open ').strip()
            parts = text.split('.')
            for end in range(1, len(parts) + 1):
                name = '.'.join(parts[:end])
                targets = [target for target in names.get(name, ()) if target != file]
                if len(targets) > 1:
                    diagnostics.append({'file': file, 'line': node.start_point.row + 1, 'reason': f'ambiguous module: {name}'})
                elif targets:
                    module_edges.add((file, targets[0]))
    edges.extend({'from': file, 'to': target, 'rewriteable': True}
                 for file, target in sorted(module_edges))
    if projects:
        counts = {name: sum(name in ordered for _, ordered in projects)
                  for name in context.files if name.endswith('.fs')}
        for name, count in counts.items():
            if count != 1:
                diagnostics.append({'file': name, 'line': 1, 'reason': 'F# unit must occur in exactly one project'})
    for file, ordered in projects:
        positions = {name: i for i, name in enumerate(ordered)}
        for edge in edges:
            if edge['from'] in positions and edge['to'] in positions and positions[edge['to']] >= positions[edge['from']]:
                diagnostics.append({'file': file, 'line': 1, 'reason': 'F# project compilation order violates dependency'})
    return Discovery(roots, sorted(edges, key=lambda e: (e['from'], e['to'])), diagnostics)


def rewrite(plan: Rewrite) -> None:
    if plan.discovery.diagnostics:
        raise ValueError(str(plan.discovery.diagnostics[0]))
    refs = [edge for edge in plan.discovery.edges if 'path_kind' in edge]
    project_dirs = {PurePosixPath(edge['from']).parent for edge in refs if edge['path_kind'] == 'project'}
    for edge in refs:
        file, target, value = edge['from'], edge['to'], edge['value']
        moved_file = plan.destination(file)
        moved_target = plan.destination(target)
        if file.endswith('.fsproj'):
            project_dir = PurePosixPath(file).parent
            before = {p for p in project_dirs if PurePosixPath(target).is_relative_to(p)}
            after = {p for p in project_dirs if PurePosixPath(moved_target).is_relative_to(p)}
            if project_dir not in after or before != after:
                raise ValueError('F# compilation unit crosses project boundary')
        if moved_file == file and moved_target == target:
            continue
        new = _relative(moved_file, moved_target, value)
        if new != value:
            plan.replace(file, edge['start'], edge['end'], new)


LANGUAGE = Language(name='fsharp', extensions=('.fs', '.fsi', '.fsx', '.fsproj'),
                    discover=discover, classify=classify, rewrite=rewrite)
