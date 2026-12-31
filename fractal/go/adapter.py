"""Read imports from one Go module at a time without invoking the Go toolchain."""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath

from fractal.language import Discovery, FileRole, Language, ScanContext, is_owner, manifest
from fractal.packages import inventory
from fractal.treesitter import sources, walk


def classify(path: PurePosixPath) -> FileRole:
    eligible = is_owner(path) and not {"vendor", "testdata"}.intersection(path.parts[:-1])
    return FileRole(owns=eligible and not path.name.endswith("_test.go"), eligible=eligible)


def _module(path: Path) -> str:
    match = re.search(r'(?m)^[ \t]*module[ \t]+([^\s]+)', path.read_text(encoding="utf-8"))
    if not match:
        raise ValueError(f"missing module directive: {path}")
    return match[1].strip('"`')


def discover(context: ScanContext) -> Discovery:
    result = inventory(context)
    modules: dict[Path, str] = {}
    paths: dict[str, Path] = {}
    targets: dict[tuple[Path, str], str] = {}
    for directory, files in result.members.items():
        path = manifest(context, files[0], "go.mod")
        if path is None:
            result.diagnostics.append({"file": files[0], "line": 1, "reason": "no enclosing go.mod"})
            result.fixed.add(directory)
            continue
        if path not in modules:
            modules[path] = _module(path)
        paths[directory] = path
        relative = (context.root / directory).relative_to(path.parent)
        if not relative.parts:
            result.fixed.add(directory)
        if "vendor" not in relative.parts and "testdata" not in relative.parts:
            targets[path, str(PurePosixPath(modules[path]) / relative)] = directory

    names: dict[str, str] = {}
    for file, _, node in sources(context, "go", result.diagnostics):
        directory = str(PurePosixPath(file).parent)
        if directory not in paths:
            continue
        path = paths[directory]
        for child in node.named_children:
            if child.type == "package_clause":
                name = (child.named_children[-1].text or b"").decode()
                if file.endswith("_test.go"):
                    name = name.removesuffix("_test")
                if name == "main":
                    result.fixed.add(directory)
                if names.setdefault(directory, name) != name:
                    result.diagnostics.append({"file": file, "line": child.start_point.row + 1,
                                               "reason": "multiple Go packages in directory"})
            elif child.type == "import_declaration":
                for spec in walk(child):
                    if spec.type != "import_spec":
                        continue
                    literal = spec.child_by_field_name("path")
                    if literal is None:
                        continue
                    target = (literal.text or b"")[1:-1].decode()
                    dependency = targets.get((path, target))
                    if dependency is not None:
                        if dependency != directory:
                            result.edges.append({"from": directory, "to": dependency, "source": file,
                                                 "rewriteable": True})
                    elif target == modules[path] or target.startswith(modules[path] + "/"):
                        result.diagnostics.append({"file": file, "line": spec.start_point.row + 1,
                                                   "reason": f"unresolved module import: {target}"})
    for issue in result.diagnostics:
        result.fixed.add(str(PurePosixPath(issue["file"]).parent))
    return result


LANGUAGE = Language(name="go", extensions=(".go",), discover=discover, classify=classify)
