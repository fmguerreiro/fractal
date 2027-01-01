"""Conservative Clojure namespace discovery and relocation without evaluation."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from fractal.language import Discovery, FileRole, Language, Rewrite, ScanContext, is_owner


_NAME = re.compile(r"[A-Za-z][A-Za-z0-9-]*(?:\.[A-Za-z][A-Za-z0-9-]*)*")
_GENERATED_CLASSES = {"defrecord", "deftype", "definterface", "defprotocol", "gen-class", "gen-interface"}
_DYNAMIC = {"require", "use", "refer", "alias", "in-ns", "create-ns", "remove-ns",
            "find-ns", "the-ns", "ns-resolve", "resolve", "requiring-resolve", "find-var",
            "ns-name", "ns-map", "ns-interns", "ns-publics", "ns-aliases", "ns-refers",
            "ns-imports", "ns-unalias", "ns-unmap", "all-ns", "symbol", "keyword", "eval",
            "load", "load-file", "load-string", "read-string", "intern", "ns"}


@dataclass
class Form:
    text: str
    start: int
    end: int
    children: list[Form] | None = None


def _forms(data: bytes) -> list[Form]:
    # Byte offsets remain valid in the presence of UTF-8 strings and comments.
    data.decode("utf-8")
    stack: list[tuple[str, int, list[Form]]] = [("", 0, [])]
    i = 0
    while i < len(data):
        c = data[i]
        if c in b" \t\r\n,":
            i += 1
        elif c == 59:
            while i < len(data) and data[i] not in b"\r\n":
                i += 1
        elif c in b"([{":
            stack.append((chr(c), i, []))
            i += 1
        elif c in b")]}":
            if len(stack) == 1 or {41: "(", 93: "[", 125: "{"}[c] != stack[-1][0]:
                raise ValueError("unbalanced reader delimiters")
            kind, start, children = stack.pop()
            stack[-1][2].append(Form(kind, start, i + 1, children))
            i += 1
        elif c == 34:
            start = i
            i += 1
            while i < len(data) and data[i] != 34:
                if data[i] == 92:
                    i += 1
                i += 1
            if i >= len(data):
                raise ValueError("unterminated string")
            i += 1
            stack[-1][2].append(Form('"', start, i))
        elif c in b"#'`~^@\\":
            raise ValueError("unsupported Clojure reader form")
        else:
            start = i
            while i < len(data) and data[i] not in b" \t\r\n,;()[]{}\"#'`~^@\\":
                i += 1
            text = data[start:i].decode("utf-8")
            if text.startswith("::"):
                raise ValueError("auto-resolved keywords are not supported")
            stack[-1][2].append(Form(text, start, i))
    if len(stack) != 1:
        raise ValueError("unbalanced reader delimiters")
    return stack[0][2]


def _walk(forms: list[Form]):
    for form in forms:
        yield form
        if form.children is not None:
            yield from _walk(form.children)


def _namespace(file: str, name: str) -> str:
    if not _NAME.fullmatch(name):
        raise ValueError(f"unsupported namespace: {name}")
    parts = PurePosixPath(file).parts
    expected = tuple(part.replace("-", "_") for part in name.split("."))
    actual = (*parts[:-1], PurePosixPath(parts[-1]).stem)
    if len(actual) < len(expected) or actual[-len(expected):] != expected:
        raise ValueError(f"namespace {name} does not match its file path")
    return PurePosixPath(*actual[:-len(expected)]).as_posix()


def _parse(file: str, data: bytes):
    forms = _forms(data)
    declarations = [f for f in forms if f.text == "(" and f.children
                    and f.children[0].text == "ns"]
    if len(declarations) != 1:
        raise ValueError("expected exactly one top-level ns declaration")
    declaration = declarations[0]
    children = declaration.children
    assert children is not None
    if len(children) < 2 or children[1].children is not None:
        raise ValueError("invalid ns declaration")
    name = children[1].text
    root = _namespace(file, name)
    imports: list[tuple[Form, str | None]] = []
    aliases: dict[str, str] = {}
    for clause in children[2:]:
        if clause.text == '"':
            continue
        if clause.text != "(" or not clause.children or clause.children[0].text != ":require":
            raise ValueError("unsupported ns clause")
        for spec in clause.children[1:]:
            if spec.text != "[" or not spec.children:
                raise ValueError("unsupported require specification")
            items = spec.children
            target = items[0]
            if target.children is not None or not _NAME.fullmatch(target.text):
                raise ValueError("unsupported required namespace")
            alias = None
            seen: set[str] = set()
            for i in range(1, len(items), 2):
                if i + 1 >= len(items) or items[i].text not in {":as", ":refer"} or items[i].text in seen:
                    raise ValueError("unsupported require option")
                option, value = items[i].text, items[i + 1]
                seen.add(option)
                if option == ":as":
                    if value.children is not None or not _NAME.fullmatch(value.text) or "." in value.text:
                        raise ValueError("unsupported namespace alias")
                    alias = value.text
                    if alias in aliases:
                        raise ValueError("duplicate namespace alias")
                    aliases[alias] = target.text
                elif value.text != "[" or value.children is None or any(
                        child.children is not None or not re.fullmatch(r"[A-Za-z*+!_?<>=$%&-][A-Za-z0-9*+!_?<>=$%&-]*", child.text)
                        for child in value.children):
                    raise ValueError("unsupported refer list")
            imports.append((target, alias))
    excluded = {id(f) for f in _walk([declaration])}
    references = []
    for form in _walk(forms):
        if form.text == "{" and form.children:
            items = iter(form.children)
            for key, value in zip(items, items):
                if (key.text in {":keys", ":syms", ":strs"} and value.children
                        and any("/" in child.text for child in value.children)):
                    raise ValueError("qualified destructuring keys are unsupported")
        if id(form) in excluded or form.children is not None or form.text == '"':
            continue
        token = form.text
        if token.startswith(":"):
            continue
        if token.split("/")[-1] in _GENERATED_CLASSES:
            raise ValueError(f"generated classes are unsupported: {token}")
        if token.split("/")[-1] in _DYNAMIC:
            raise ValueError(f"dynamic namespace operation is unsupported: {token}")
        if "/" in token and not token.startswith("/"):
            prefix, suffix = token.split("/", 1)
            if not suffix or "/" in suffix:
                raise ValueError(f"unsupported qualified symbol: {token}")
            if _NAME.fullmatch(prefix):
                aliased = prefix in aliases
                references.append((form, aliases[prefix] if aliased else prefix, aliased))
    return name, root, children[1], imports, references


def _read(context: ScanContext):
    parsed = {}
    diagnostics: list[dict[str, Any]] = []
    for file in sorted(context.files):
        try:
            parsed[file] = _parse(file, (context.root / file).read_bytes())
        except (ValueError, UnicodeError) as error:
            diagnostics.append({"file": file, "line": 1, "reason": str(error)})
    names: dict[str, str] = {}
    for file, (name, _, _, _, _) in parsed.items():
        if name in names:
            diagnostics.append({"file": file, "line": 1, "reason": f"ambiguous namespace: {name}"})
        else:
            names[name] = file
    return parsed, names, diagnostics


def classify(path: PurePosixPath) -> FileRole:
    owned = is_owner(path) and not path.name.endswith("_test.clj")
    return FileRole(owns=owned, eligible=owned)


def discover(context: ScanContext) -> Discovery:
    parsed, names, diagnostics = _read(context)
    edges: list[dict[str, Any]] = []
    for file, (_, _, _, imports, references) in parsed.items():
        for name in [*(form.text for form, _ in imports), *(name for _, name, _ in references)]:
            target = names.get(name)
            if target is not None and target != file:
                edges.append({"from": file, "to": target, "rewriteable": True})
    roots = dict.fromkeys(context.files, context.directory.relative_to(context.root).as_posix())
    return Discovery(roots, edges, diagnostics, fixed=set(context.files) if diagnostics else set())


def rewrite(plan: Rewrite) -> None:
    parsed, names, diagnostics = _read(plan.context)
    if diagnostics:
        raise ValueError(diagnostics[0]["reason"])
    renamed = {}
    for file, (name, root, declaration, _, _) in parsed.items():
        destination = plan.destination(file)
        if destination == file:
            continue
        path = PurePosixPath(destination)
        root_path = PurePosixPath(root)
        try:
            relative = path.relative_to(root_path)
        except ValueError as error:
            raise ValueError(f"destination is outside namespace root: {destination}") from error
        parts = (*relative.parts[:-1], relative.stem)
        if any(not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", part) for part in parts):
            raise ValueError(f"unsupported destination namespace: {destination}")
        new_name = ".".join(part.replace("_", "-") for part in parts)
        if new_name in names and names[new_name] != file:
            raise ValueError(f"destination namespace already exists: {new_name}")
        if new_name in renamed.values():
            raise ValueError(f"ambiguous destination namespace: {new_name}")
        renamed[name] = new_name
        plan.replace(file, declaration.start, declaration.end, new_name)
    for file, (_, _, _, imports, references) in parsed.items():
        for form, _ in imports:
            if form.text in renamed:
                plan.replace(file, form.start, form.end, renamed[form.text])
        for form, name, aliased in references:
            if not aliased and name in renamed:
                plan.replace(file, form.start, form.end,
                             renamed[name] + "/" + form.text.split("/", 1)[1])


LANGUAGE = Language(name="clojure", extensions=(".clj", ".cljs", ".cljc"),
                    discover=discover, classify=classify, rewrite=rewrite)
