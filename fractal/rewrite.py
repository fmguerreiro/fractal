"""Turn a policy scan into byte edits and check the resulting source tree."""

from __future__ import annotations

import difflib
import stat
import tempfile
from collections import Counter
from pathlib import Path, PurePosixPath
from typing import Any

from fractal import code_graph, detect
from fractal.inventory import EXCLUDED_DIRS, list_sources
from fractal.language import Discovery, Language, Rewrite, ScanContext
from fractal.placement import plan as placement
from fractal.registry import LANGUAGES

Snapshot = dict[str, tuple[bytes, int]]


def _reject(diagnostics: list[dict[str, Any]]) -> None:
    if diagnostics:
        first = diagnostics[0]
        raise ValueError(f"{first['file']}:{first['line']}: {first['reason']}")


def capture(root: Path, languages: list[Language], policy: Path) -> Snapshot:
    path = root / policy
    if path.resolve() != path or not path.is_relative_to(root):
        raise ValueError("rewrite policy must be a regular file inside the checkout")
    extensions = tuple(ext for language in languages for ext in language.extensions)
    manifests = tuple(name for language in languages for name in language.manifests)
    names, diagnostics, _ = list_sources(root, root, extensions, filenames=manifests, check_excluded=True)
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
    return snapshot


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


def _validate(plan: Rewrite, root: Path, policy: dict[str, Any]) -> None:
    language = LANGUAGES[plan.context.args.language]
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


def prepare(context: ScanContext, discovery: Discovery, report: dict[str, Any]) -> Rewrite:
    _reject(discovery.diagnostics)
    units = {move['from']: move['to'] for move in report['preview']['moves']}
    plan = Rewrite(context, discovery, units)
    if units:
        _check_paths(plan)
        rewrite = LANGUAGES[context.args.language].rewrite
        assert rewrite is not None
        rewrite(plan)
    return plan


def _stage(root: Path, snapshot: Snapshot, omitted: Snapshot) -> None:
    for file, (data, _) in snapshot.items():
        if file not in omitted:
            path = root / file
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open('xb') as stream:
                stream.write(data)


def execute(plans: list[Rewrite], before: Snapshot, policy: dict[str, Any],
            found: detect.Detection | None) -> dict[str, str]:
    from fractal.transaction import publish

    context = plans[0].context
    originals: Snapshot = {}
    updates: Snapshot = {}
    diffs = {}
    for plan in plans:
        changed = plan.moves.keys() | plan.edits.keys()
        sources = {file: before[file] for file in changed}
        if changed & originals.keys():
            raise ValueError("multiple scanners would rewrite the same file")
        for file, (data, mode) in sources.items():
            destination = plan.destination(file)
            if destination in updates:
                raise ValueError(f"conflicting rewrite destination: {destination}")
            updates[destination] = plan.render(file, data), mode
        originals.update(sources)
        diffs[plan.context.args.language] = _diff(plan, sources, updates)
    if not originals:
        return diffs

    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch).resolve()
        _stage(root, before, originals)
        _stage(root, updates, {})
        for plan in plans:
            _validate(plan, root, policy)
    languages = [LANGUAGES[plan.context.args.language] for plan in plans]
    if (found is not None and detect.detect(context.root, context.root) != found
            or capture(context.root, languages, context.args.policy) != before):
        raise ValueError("source inventory or policy changed during rewrite")
    for plan in plans:
        _check_paths(plan)
    if context.args.apply:
        prune = [unit for plan in plans if plan.discovery.members for unit in plan.units]
        publish(context.root, originals, updates, prune=prune)
    return diffs
