"""Turn a policy scan into byte edits and check the resulting source tree."""

from __future__ import annotations

import difflib
import stat
import tempfile
from collections import Counter
from pathlib import Path, PurePosixPath
from typing import Any

from fractal import code_graph
from fractal.inventory import EXCLUDED_DIRS, list_sources
from fractal.language import Discovery, Language, Rewrite, ScanContext
from fractal.placement import plan as placement

Snapshot = dict[str, tuple[bytes, int]]


def _reject(diagnostics: list[dict[str, Any]]) -> None:
    if diagnostics:
        first = diagnostics[0]
        raise ValueError(f"{first['file']}:{first['line']}: {first['reason']}")


def capture(root: Path, language: Language, policy: Path) -> tuple[list[str], Snapshot]:
    path = root / policy
    if path.resolve() != path or not path.is_relative_to(root):
        raise ValueError("rewrite policy must be a regular file inside the checkout")
    names, diagnostics, _ = list_sources(root, root, language.extensions, filenames=language.manifests,
                                         check_excluded=True)
    _reject(diagnostics)
    relative = path.relative_to(root).as_posix()
    if relative in names:
        raise ValueError("rewrite policy overlaps a source or manifest")
    snapshot: Snapshot = {}
    for name in [*names, relative]:
        file = root / name
        info = file.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError(f"expected a regular, unlinked file: {name}")
        snapshot[name] = file.read_bytes(), stat.S_IMODE(info.st_mode)
    return [name for name in names if name.endswith(language.extensions)], snapshot


def _check_paths(plan: Rewrite) -> None:
    root = plan.context.root
    if plan.discovery.members:
        for old, new in plan.units.items():
            members = set(plan.discovery.members[old])
            pending = [root / old]
            while pending:
                for child in pending.pop().iterdir():
                    relative = child.relative_to(root).as_posix()
                    if relative in members or relative in plan.discovery.members:
                        continue
                    if child.is_dir() and not child.is_symlink() and child.name != "testdata":
                        pending.append(child)
                    else:
                        raise ValueError(f"untracked package resource: {relative}")
            target = root / new
            if target.exists() and (not target.is_dir() or any(target.iterdir())):
                raise ValueError(f"occupied package destination: {new}")
    for new in plan.moves.values():
        path = root / code_graph.policy_path(new)
        if EXCLUDED_DIRS.intersection(PurePosixPath(new).parts) or path.resolve() != path:
            raise ValueError(f"invalid rewrite destination: {new}")
        if path.exists() or path.is_symlink():
            raise ValueError(f"occupied rewrite destination: {new}")
        for parent in path.parents:
            if parent.exists():
                if not parent.is_dir():
                    raise ValueError(f"rewrite destination blocked by file: {new}")
                break


def _references(discovery: Discovery, units: dict[str, str], moves: dict[str, str]) -> Counter[tuple[Any, ...]]:
    result = Counter()
    for edge in discovery.edges:
        source, target = edge['from'], edge['to']
        file = edge.get('source', source)
        declaration = edge.get('declaration', False)
        if declaration and target in moves:
            # A relocated Rust module is declared by its new parent, not its old one.
            directory = PurePosixPath(moves[target]).parent
            source = file = next((p for p in (f'{directory}.rs', f'{directory}/mod.rs')
                                  if p in discovery.roots_by_file), '')
        result[units.get(source, source), units.get(target, target), moves.get(file, file),
               edge.get('ownership', True), declaration, edge['rewriteable']] += 1
    return result


def _validate(plan: Rewrite, after: Snapshot, language: Language, policy: dict[str, Any]) -> None:
    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch).resolve()
        for file, (data, _) in after.items():
            path = root / file
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open('xb') as stream:
                stream.write(data)
        files = sorted(plan.destination(name) for name in plan.context.files)
        staged = ScanContext(root, root, files, True, [], plan.context.args)
        checked = language.discover(staged)
        _reject(checked.diagnostics)
        if _references(plan.discovery, plan.units, plan.moves) != _references(checked, {}, {}):
            raise ValueError("rewritten references no longer match the original dependencies")
        graph, _ = code_graph.build(checked, policy, language, False)
        if placement(graph)['moves']:
            raise ValueError("proposed layout is not stable under this policy")


def _diff(plan: Rewrite, before: Snapshot, after: Snapshot) -> str:
    lines = []
    for old in sorted(before):
        new = plan.destination(old)
        original = before[old][0].decode().splitlines(keepends=True)
        updated = after[new][0].decode().splitlines(keepends=True)
        if old != new:
            lines.extend((f"rename from {old}\n", f"rename to {new}\n"))
        for line in difflib.unified_diff(original, updated, f'a/{old}', f'b/{new}'):
            lines.append(line if line.endswith('\n') else line + '\n\\ No newline at end of file\n')
    return ''.join(lines)


def execute(context: ScanContext, discovery: Discovery, before: Snapshot,
            report: dict[str, Any], policy: dict[str, Any], language: Language) -> None:
    from fractal.transaction import publish

    _reject(discovery.diagnostics)
    units = {move['from']: move['to'] for move in report['preview']['moves']}
    plan = Rewrite(context, discovery, units)
    if not units:
        report['diff'] = ''
        return
    _check_paths(plan)
    assert language.rewrite is not None
    language.rewrite(plan)
    changed = plan.moves.keys() | plan.edits.keys()
    originals = {file: before[file] for file in changed}
    updates = {plan.destination(file): (plan.render(file, data), mode)
               for file, (data, mode) in originals.items()}
    after = {file: value for file, value in before.items() if file not in changed}
    after.update(updates)
    _validate(plan, after, language, policy)
    if capture(context.root, language, context.args.policy)[1] != before:
        raise ValueError("source inventory or policy changed during rewrite")
    _check_paths(plan)
    report['diff'] = _diff(plan, originals, updates)
    if context.args.apply:
        publish(context.root, originals, updates, prune=units if discovery.members else ())
