"""Detect scanner inputs without running parsers or project commands."""

from __future__ import annotations

from dataclasses import dataclass
from importlib.util import find_spec
from pathlib import Path, PurePosixPath
import re
import shutil

from fractal.inventory import list_sources
from fractal.registry import LANGUAGES, for_extension
from fractal.swift.index import library_path
from fractal.terraform.scan import CONFIG_SUFFIXES, MOCK_SUFFIXES, TEST_SUFFIXES

SUFFIXES = tuple(sorted({suffix for language in LANGUAGES.values() for suffix in language.extensions}
                        | set(CONFIG_SUFFIXES + TEST_SUFFIXES + MOCK_SUFFIXES)))
_MANIFESTS = ("CMakeLists.txt", "meson.build")
_CPP = set(LANGUAGES["cpp"].extensions) - {".c", ".h"}
_AUXILIARY = {".inc", ".uid", ".res", ".scn", ".tscn", ".tres", ".godot", ".fsproj", ".cabal"}
_TREE_SITTER = {"csharp", "dart", "elixir", "fortran", "fsharp", "gdscript", "go", "haskell",
                "java", "julia", "kotlin", "lua", "nix", "ocaml", "php", "ruby", "rust",
                "scala", "solidity", "swift", "zig"}


@dataclass
class Detection:
    languages: dict[str, list[str]]
    files: list[str]
    diagnostics: list[dict]

    def scanners(self) -> dict[str, list[str]]:
        groups: dict[object, list[str]] = {}
        for name in self.languages:
            scanner = LANGUAGES[name].discover if name != "terraform" else "terraform"
            groups.setdefault(scanner, []).append(name)
        return {names[0]: names for names in groups.values()}


def _header_languages(path: PurePosixPath, clues: dict[PurePosixPath, set[str]],
                      manifests: dict[PurePosixPath, set[str]]) -> set[str]:
    # The closest directory's source files take precedence over its manifest.
    for parent in (path.parent, *path.parent.parents):
        if clues.get(parent):
            return clues[parent]
        if manifests.get(parent):
            return manifests[parent]
    return {"c"}


def _manifest_languages(path: Path) -> set[str]:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return set()
    found = set()
    tokens = re.finditer(r'''#[^\n]*|"(?:\\.|[^"\\])*"|'[^']*'|[\w+.-]+|[()]''', text)
    words = (token[0] for token in tokens if not token[0].startswith("#"))
    for command in words:
        if command.lower() not in ("project", "enable_language") or next(words, None) != "(":
            continue
        if command.lower() == "project":
            next(words, None)  # Skip the project name.
        for word in words:
            if word == ")":
                break
            if word.upper() in ("DESCRIPTION", "HOMEPAGE_URL"):
                next(words, None)
                continue
            language = word.strip("'\"").upper()
            if language in ("CXX", "C++", "CPP"):
                found.add("cpp")
            elif language == "C":
                found.add("c")
    return found


def detect(root: Path, directory: Path) -> Detection:
    candidates, diagnostics, _ = list_sources(root, directory, SUFFIXES, filenames=_MANIFESTS)
    manifests: dict[PurePosixPath, set[str]] = {}
    files = []
    clues: dict[PurePosixPath, set[str]] = {}
    headers = []
    languages: dict[str, list[str]] = {}
    for file in candidates:
        path = PurePosixPath(file)
        if path.name in _MANIFESTS:
            manifests.setdefault(path.parent, set()).update(_manifest_languages(root / file))
            continue
        files.append(file)
        suffix = path.suffix
        if suffix == ".h":
            headers.append(path)
            continue
        if suffix == ".c" or suffix in _CPP:
            name = "c" if suffix == ".c" else "cpp"
            clues.setdefault(path.parent, set()).add(name)
        elif path.name.endswith(CONFIG_SUFFIXES + TEST_SUFFIXES):
            name = "terraform"
        elif suffix in _AUXILIARY or path.name.endswith((".d.ts", ".d.mts", ".d.cts") + MOCK_SUFFIXES):
            continue
        elif suffix in {".vue", ".svelte", ".astro"}:
            name = suffix[1:]
        else:
            name = for_extension(suffix).name
        languages.setdefault(name, []).append(file)
    for header in headers:
        for name in _header_languages(header, clues, manifests):
            languages.setdefault(name, []).append(header.as_posix())
    if headers:
        for name in ("c", "cpp"):
            if name in languages:
                languages[name].sort()
    return Detection(dict(sorted(languages.items())), files, diagnostics)


def missing(name: str) -> list[str]:
    """Check scanner prerequisites without parsing any project sources."""
    absent = []
    if name in _TREE_SITTER:
        for module in ("tree_sitter", "tree_sitter_" + ("c_sharp" if name == "csharp" else name)):
            if find_spec(module) is None:
                absent.append(module)
    tools = {"c": ("clang",), "cpp": ("clang", "clang++"), "swift": ("swiftc",),
             "terraform": ("go",), "typescript": ("node",), "vue": ("node",),
             "svelte": ("node",), "astro": ("node",)}
    absent.extend(tool for tool in tools.get(name, ()) if shutil.which(tool) is None)
    if name == "swift" and "swiftc" not in absent:
        try:
            library_path()
        except ValueError:
            absent.append("libIndexStore")
    if name in {"typescript", "vue", "svelte", "astro"}:
        homes = (Path(__file__).resolve().parent.parent, Path.home() / ".cache" / "fractal")
        if not any((home / "node_modules/typescript/lib/typescript.js").is_file() for home in homes):
            absent.append("typescript")
    return absent
