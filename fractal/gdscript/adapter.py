"""Discover and relocate literal Godot resource references without running Godot."""

from __future__ import annotations

import posixpath
import re
from pathlib import PurePosixPath

from fractal.language import Discovery, FileRole, Language, Rewrite, ScanContext, is_owner
from fractal.treesitter import parser, walk


_MOVABLE = (".gd", ".tscn", ".tres")
_STRING = re.compile(rb'"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)*\'')
_PATH = re.compile(rb'\bpath\s*=\s*("(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)*\')')


def classify(path: PurePosixPath) -> FileRole:
    owned = is_owner(path)
    return FileRole(owns=owned, eligible=owned and path.suffix in _MOVABLE)


def _included(file: str) -> bool:
    path = PurePosixPath(file)
    return ".godot" not in path.parts and (path.suffix != ".godot" or path.name == "project.godot")


def _project(file: str, files: set[str]) -> str:
    parent = PurePosixPath(file).parent
    for directory in (parent, *parent.parents):
        if str(directory / "project.godot") in files:
            return str(directory)
    raise ValueError("no project.godot in the scanned inventory")


def _literal(source: bytes, start: int, end: int) -> str:
    value = source[start:end]
    if len(value) < 2 or value[0] not in (34, 39) or value[-1] != value[0] or b"\\" in value:
        raise ValueError("escaped or non-literal resource path")
    try:
        return value[1:-1].decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError("resource path is not UTF-8") from error


def _target(file: str, root: str, path: str, files: set[str]) -> str | None:
    if path.startswith("uid://"):
        raise ValueError("UID references cannot be safely relocated")
    if path.startswith("res://"):
        target = posixpath.normpath(posixpath.join(root, path[6:]))
    elif "://" in path or path.startswith("/"):
        raise ValueError(f"unsupported resource path: {path}")
    else:
        target = posixpath.normpath(posixpath.join(posixpath.dirname(file), path))
    if target == root or (root != "." and not target.startswith(root + "/")) or target.startswith("../"):
        raise ValueError(f"resource path leaves project: {path}")
    if target.endswith((".scn", ".res", ".uid")):
        raise ValueError(f"unsupported binary or sidecar resource: {path}")
    if target.endswith(_MOVABLE):
        if target not in files:
            raise ValueError(f"resource not in scanned inventory: {path}")
        return target
    # Other assets are not moved by this adapter. Do not open or follow them.
    return None


def _script_references(source: bytes):
    tree = parser("gdscript").parse(source).root_node
    if tree.has_error:
        raise ValueError("malformed GDScript syntax")
    required = set()
    for node in walk(tree):
        if node.type == "class_name_statement":
            raise ValueError("global class names cannot be tracked safely")
        if node.type == "identifier" and source[node.start_byte:node.end_byte] in (b"ResourceLoader", b"FileAccess"):
            parent = node.parent
            if (parent is None or parent.type != "attribute"
                    or not source[parent.start_byte:parent.end_byte].startswith(b"ResourceLoader.load(")):
                raise ValueError("unsupported resource or file access")
        if node.type == "extends_statement":
            required.update((n.start_byte, n.end_byte) for n in node.named_children if n.type == "string")
        if node.type != "identifier" or node.text not in (b"load", b"preload", b"change_scene_to_file"):
            continue
        call = node.parent
        if call is None or call.type not in {"call", "attribute_call"} or call.named_children[0] != node:
            raise ValueError("indirect resource loading cannot be tracked")
        scene = node.text == b"change_scene_to_file"
        if scene or call.type == "attribute_call":
            receiver = b"get_tree()." if scene else b"ResourceLoader."
            if call.parent is None or source[call.parent.start_byte:call.start_byte].strip() != receiver:
                raise ValueError("unsupported resource loader")
        args = call.child_by_field_name("arguments")
        if args is None or len(args.named_children) != 1 or args.named_children[0].type != "string":
            raise ValueError("dynamic resource loading cannot be tracked")
        arg = args.named_children[0]
        if node.text != b"preload" and not _literal(source, arg.start_byte, arg.end_byte).startswith("res://"):
            raise ValueError("runtime resource loads require a path starting with res://")
        required.add((arg.start_byte, arg.end_byte))
    for start, end in sorted(required):
        yield start + 1, end - 1, _literal(source, start, end), False


def _text_references(file: str, source: bytes):
    offset = 0
    section = b""
    for line in source.splitlines(keepends=True):
        stripped = line.strip()
        if file.endswith("project.godot"):
            if stripped.startswith(b"[") and stripped.endswith(b"]"):
                section = stripped[1:-1].strip()
            elif b"=" in line and not stripped.startswith((b";", b"#")):
                key, value = line.split(b"=", 1)
                match = _STRING.search(value)
                if match and (section == b"autoload" or (section == b"application" and key.strip() == b"run/main_scene")):
                    start = len(key) + 1 + match.start()
                    end = len(key) + 1 + match.end()
                    path = _literal(line, start, end)
                    starred = section == b"autoload" and path.startswith("*")
                    yield offset + start + 1 + starred, offset + end - 1, path[1:] if starred else path, False
        elif re.match(rb"\[ext_resource\b", stripped):
            match = _PATH.search(line)
            if not match or b"]" not in line[match.end():]:
                raise ValueError("expected a single-line external resource with a literal path")
            start, end = match.span(1)
            path = _literal(line, start, end)
            uid = bool(re.search(rb'\buid\s*=', line))
            yield offset + start + 1, offset + end - 1, path, uid
        elif re.match(rb"\[gd_(?:scene|resource)\b", stripped):
            if b"]" not in stripped or re.search(rb'\buid\s*=', line):
                raise ValueError("multiline headers and resource UIDs cannot be safely relocated")
        offset += len(line)


def _scan(context: ScanContext):
    files = {file for file in context.files if _included(file)}
    for file in sorted(files):
        try:
            if file.endswith((".uid", ".scn", ".res")):
                raise ValueError("UID sidecars and binary Godot resources cannot be safely relocated")
            root = _project(file, files)
            source = (context.root / file).read_bytes()
            references = _script_references(source) if file.endswith(".gd") else _text_references(file, source)
            for start, end, path, uid in references:
                target = _target(file, root, path, files)
                if uid and target is not None:
                    raise ValueError("UID references to movable resources cannot be safely relocated")
                yield file, root, start, end, path, target, None
        except ValueError as error:
            yield file, None, 0, 0, None, None, str(error)


def discover(context: ScanContext) -> Discovery:
    root = context.directory.relative_to(context.root).as_posix()
    roots = dict.fromkeys((file for file in context.files if _included(file)), root)
    edges, diagnostics = [], []
    for file, _, _, _, _, target, error in _scan(context):
        if error:
            diagnostics.append({"file": file, "line": 1, "reason": error})
        elif target is not None:
            edges.append({"from": file, "to": target, "rewriteable": True})
    return Discovery(roots, edges, diagnostics)


def rewrite(plan: Rewrite) -> None:
    for file, root, start, end, path, target, error in _scan(plan.context):
        if error is not None:
            raise ValueError(f"{file}: {error}")
        assert path is not None and root is not None
        new_file = plan.destination(file)
        if target is None:
            if new_file != file and not path.startswith("res://"):
                raise ValueError(f"relative asset reference in moved file: {file}")
            continue
        new_target = plan.destination(target)
        if path.startswith("res://"):
            relative = posixpath.relpath(new_target, root)
            if relative.startswith("../"):
                raise ValueError(f"resource moved outside Godot project: {new_target}")
            new_path = "res://" + relative
        else:
            new_path = posixpath.relpath(new_target, posixpath.dirname(new_file) or ".")
        if new_path != path:
            plan.replace(file, start, end, new_path)


LANGUAGE = Language(name="gdscript", extensions=(".gd", ".tscn", ".tres", ".godot", ".uid", ".scn", ".res"),
                    discover=discover, classify=classify, rewrite=rewrite, manifests=("project.godot",))
