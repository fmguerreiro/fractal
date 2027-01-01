"""Component files and their JavaScript/TypeScript dependencies."""

from __future__ import annotations

import json
import posixpath
import subprocess
from pathlib import Path, PurePosixPath

from fractal.language import Discovery, FileRole, Language, Rewrite, ScanContext, is_owner


EXTENSIONS = ('.vue', '.svelte', '.astro', '.ts', '.tsx', '.mts', '.cts', '.js', '.jsx', '.mjs', '.cjs')


def _scan(context: ScanContext) -> dict[str, list[dict[str, str | int]]]:
    sources = {}
    root = context.root.resolve()
    for file in context.files:
        path = root / file
        if (PurePosixPath(file).is_absolute() or '..' in PurePosixPath(file).parts
                or path.resolve() != path or not path.is_file()):
            raise ValueError(f'not a regular source file: {file}')
        sources[file] = path.read_bytes().decode('utf-8')
    try:
        result = subprocess.run(['node', str(Path(__file__).with_name('scan.js'))],
                                input=json.dumps(sources), text=True, capture_output=True, check=False)
    except FileNotFoundError as error:
        raise ValueError('component scan requires Node.js') from error
    if result.returncode:
        raise ValueError(f'component scan failed: {result.stderr.strip()}')
    return json.loads(result.stdout)


def discover(context: ScanContext) -> Discovery:
    result = _scan(context)
    edges = [{'from': ref['file'], 'to': ref['target'], 'rewriteable': True,
              'start': ref['start'], 'end': ref['end'], 'style': ref['style']}
             for ref in result['references']]
    directory = context.directory.relative_to(context.root).as_posix()
    return Discovery(dict.fromkeys(context.files, directory), edges, result['diagnostics'])


def rewrite(plan: Rewrite) -> None:
    for ref in plan.discovery.edges:
        source, target = ref['from'], ref['to']
        if plan.destination(source) == source and plan.destination(target) == target:
            continue
        destination = plan.destination(target)
        style = ref['style']
        if style == 'extensionless':
            destination = posixpath.splitext(destination)[0]
        elif style == 'index':
            destination = posixpath.dirname(destination)
        elif style.startswith('.'):
            destination = posixpath.splitext(destination)[0] + style
        spec = posixpath.relpath(destination, posixpath.dirname(plan.destination(source)) or '.')
        if not spec.startswith('.'):
            spec = './' + spec
        if any(char in spec for char in "'\"\\?#") or any(ord(char) < 32 for char in spec):
            raise ValueError(f'unsafe rewritten module path: {spec!r}')
        plan.replace(source, ref['start'], ref['end'], spec)


def classify(path: PurePosixPath) -> FileRole:
    owns = is_owner(path)
    eligible = path.suffix in EXTENSIONS and not path.name.endswith(('.d.ts', '.d.mts', '.d.cts'))
    return FileRole(owns, owns and eligible)


def _language(name: str) -> Language:
    return Language(name=name, extensions=EXTENSIONS, discover=discover, classify=classify, rewrite=rewrite)


VUE = _language('vue')
SVELTE = _language('svelte')
ASTRO = _language('astro')
