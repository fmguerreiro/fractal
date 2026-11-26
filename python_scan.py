from __future__ import annotations

import ast
import tokenize
from collections import defaultdict
from pathlib import Path, PurePosixPath


def _source_roots(root: Path, directory: Path, files: list[PurePosixPath], declared: list[str]) -> list[PurePosixPath]:
    scope = PurePosixPath(directory.relative_to(root).as_posix())
    if declared:
        roots = set()
        for name in declared:
            source = PurePosixPath(name)
            absolute = root / source
            if (source.is_absolute() or '..' in source.parts or '\\' in name or source.as_posix() != name
                    or absolute.resolve() != absolute or not absolute.is_dir()
                    or not (source.is_relative_to(scope) or scope.is_relative_to(source))):
                raise ValueError(f"invalid Python source root for {scope}: {name}")
            roots.add(source)
    else:
        src_directories = {parent for file in files for parent in file.parents if parent.name == 'src'}
        roots = {source for source in src_directories if source == scope / 'src' or
                 (source.is_relative_to(scope) and (root / source.parent / 'pyproject.toml').is_file())}
        if not roots:
            roots = {scope}
    ordered = sorted(roots)
    for index, source in enumerate(ordered):
        if any(source.is_relative_to(other) or other.is_relative_to(source) for other in ordered[:index]):
            raise ValueError(f"overlapping Python source roots at {source}; use --source-root to choose")
    return ordered


def _file_scope(file: PurePosixPath, sources: list[PurePosixPath]) -> PurePosixPath:
    for source in sources:
        if file.is_relative_to(source):
            return source
    for parent in reversed(file.parents):
        if not any(source.is_relative_to(parent) for source in sources):
            return parent
    return file


def _module(file: PurePosixPath, base: PurePosixPath) -> tuple[str, ...]:
    relative = file.relative_to(base)
    parts = relative.parent.parts if relative.stem == '__init__' else relative.with_suffix('').parts
    return parts if all(part.isidentifier() for part in parts) else ()


def _relative(package: tuple[str, ...], level: int, module: str) -> str | None:
    if level > len(package):
        return None
    parts = package[:len(package) - level + 1]
    return '.'.join((*parts, module)) if module else '.'.join(parts)


def discover(root: Path, directory: Path, files: list[str], source_roots: list[str]) -> tuple[dict[str, str], list[dict], list[dict]]:
    paths = [PurePosixPath(file) for file in files]
    sources = _source_roots(root, directory, paths, source_roots)
    scopes = {file: _file_scope(file, sources) for file in paths}
    indexed = set(paths)
    source_set = set(sources)
    modules = defaultdict(lambda: defaultdict(list))
    namespaces = defaultdict(set)
    names = {}
    for file, scope in scopes.items():
        base = scope
        if scope == file or (scope not in source_set and any(scope / name in indexed for name in ('__init__.py', '__init__.pyi'))):
            base = scope.parent
        name = _module(file, base)
        names[file] = name
        if not name:
            continue
        context = None if scope in source_set else scope
        modules[context]['.'.join(name)].append(file)
        namespaces[context].update('.'.join(name[:end]) for end in range(1, len(name)))

    edges = []
    diagnostics = []
    for file, scope in scopes.items():
        path = file.as_posix()

        def warn(line, reason):
            diagnostics.append({'file': path, 'line': line, 'reason': reason})

        try:
            with tokenize.open(root / file) as stream:
                text = stream.read()
                supported = file.suffix == '.py' and stream.encoding == 'utf-8'
            tree = ast.parse(text, filename=path)
        except (SyntaxError, UnicodeError) as error:
            warn(getattr(error, 'lineno', None) or 1, str(error))
            continue

        name = names[file]
        package = name if file.stem == '__init__' else name[:-1]
        local = modules[scope] if scope not in source_set else {}
        global_modules = modules[None]
        local_namespaces = namespaces[scope] if scope not in source_set else set()
        global_namespaces = namespaces[None]
        references: dict[PurePosixPath, bool] = {}
        lines = text.splitlines()

        def targets(module):
            return (*global_modules.get(module, ()), *local.get(module, ()))

        def namespace(module):
            return module in global_namespaces or module in local_namespaces

        def observe(module, node, rewriteable, required=False):
            found = targets(module)
            if not found:
                top = module.partition('.')[0]
                if not namespace(module) and (required or targets(top) or namespace(top)):
                    warn(node.lineno, f'unresolved local import: {module}')
                return
            if len(found) > 1:
                implementations = [target for target in found if target.suffix == '.py']
                if len(implementations) != 1 or any(target.with_suffix('.py') != implementations[0] for target in found):
                    warn(node.lineno, f'ambiguous local import: {module}')
                    return
                rewriteable = False
            if rewriteable and node.end_lineno != node.lineno:
                rewriteable = not any('#' in line for line in lines[node.lineno - 1:node.end_lineno])
            for target in found:
                references[target] = (references.get(target, True) and supported and rewriteable
                                      and target.suffix == '.py')

        dynamic = {'__import__'}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module == 'importlib':
                dynamic.update(alias.asname or alias.name for alias in node.names if alias.name == 'import_module')
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    observe(alias.name, node, alias.asname is not None or '.' not in alias.name)
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ''
                if node.level:
                    module = _relative(package, node.level, module)
                    if module is None:
                        warn(node.lineno, 'relative import escapes its package')
                        continue
                observe(module, node, True, required=bool(node.level))
                for alias in node.names:
                    child = f'{module}.{alias.name}'
                    if targets(child):
                        observe(child, node, False)
                    elif alias.name != '*' and namespace(module) and not (targets(module) or namespace(child)):
                        warn(node.lineno, f'unresolved local import: {child}')
            elif isinstance(node, ast.Call) and (
                isinstance(node.func, ast.Name) and node.func.id in dynamic or
                isinstance(node.func, ast.Attribute) and node.func.attr in {'import_module', '__import__'}
            ):
                argument = node.args[0] if node.args else next((arg.value for arg in node.keywords if arg.arg == 'name'), None)
                if not isinstance(argument, ast.Constant) or not isinstance(argument.value, str) or argument.value.startswith('.'):
                    warn(node.lineno, 'dynamic import cannot be resolved statically')
                else:
                    observe(argument.value, node, False)
        edges.extend({'from': path, 'to': target.as_posix(), 'rewriteable': rewriteable}
                     for target, rewriteable in sorted(references.items()))
    return {file.as_posix(): scope.as_posix() for file, scope in scopes.items()}, edges, diagnostics
