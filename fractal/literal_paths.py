"""Resolve explicit file paths against the inventory and edit their byte spans."""

from __future__ import annotations

import posixpath

from fractal.language import Discovery, Rewrite, ScanContext


def inventory(context: ScanContext) -> Discovery:
    root = context.directory.relative_to(context.root).as_posix()
    return Discovery(dict.fromkeys(context.files, root), [], [])


def issue(found: Discovery, file: str, node, reason: str) -> None:
    found.fixed.add(file)
    found.diagnostics.append({'file': file, 'line': node.start_point.row + 1, 'reason': reason})


def reference(found: Discovery, file: str, node, *, quoted: bool = True, rooted: bool = False,
              default_file: str | None = None) -> None:
    start, end = node.start_byte + quoted, node.end_byte - quoted
    value = (node.text[1:-1] if quoted else node.text).decode()
    base = '' if rooted else posixpath.dirname(file)
    target = posixpath.normpath(posixpath.join(base, value))
    directory = target not in found.roots_by_file
    if directory and default_file:
        target = posixpath.normpath(posixpath.join(target, default_file))
    if not value or '\\' in value or target not in found.roots_by_file:
        issue(found, file, node, f'unresolved or unsupported local path: {value}')
        return
    found.edges.append({'from': file, 'to': target, 'rewriteable': True,
                        'start': start, 'end': end, 'rooted': rooted,
                        'directory': directory})


def rewrite(plan: Rewrite) -> None:
    for edge in plan.discovery.edges:
        source, target = edge['from'], edge['to']
        if source not in plan.moves and target not in plan.moves:
            continue
        path = plan.destination(target)
        if edge['directory']:
            path = posixpath.dirname(path)
        if not edge['rooted']:
            path = posixpath.relpath(path or '.', posixpath.dirname(plan.destination(source)) or '.')
            if not path.startswith('../'):
                path = './' + path
        if any(c in path for c in ('"', "'", '\\', '\n', '\r', '${')):
            raise ValueError(f'unsupported characters in import path: {path}')
        plan.replace(source, edge['start'], edge['end'], path)
