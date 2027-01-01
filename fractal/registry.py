"""Built-in file-language adapters."""

from __future__ import annotations

from fractal.clang.adapter import C, CPP
from fractal.clojure.adapter import LANGUAGE as CLOJURE
from fractal.components.adapter import ASTRO, SVELTE, VUE
from fractal.csharp.adapter import LANGUAGE as CSHARP
from fractal.dart.adapter import LANGUAGE as DART
from fractal.elixir.adapter import LANGUAGE as ELIXIR
from fractal.fortran.adapter import LANGUAGE as FORTRAN
from fractal.fsharp.adapter import LANGUAGE as FSHARP
from fractal.gdscript.adapter import LANGUAGE as GDSCRIPT
from fractal.gleam.adapter import LANGUAGE as GLEAM
from fractal.go.adapter import LANGUAGE as GO
from fractal.haskell.adapter import LANGUAGE as HASKELL
from fractal.java.adapter import LANGUAGE as JAVA
from fractal.julia.adapter import LANGUAGE as JULIA
from fractal.kotlin.adapter import LANGUAGE as KOTLIN
from fractal.language import Language
from fractal.lua.adapter import LANGUAGE as LUA
from fractal.nix.adapter import LANGUAGE as NIX
from fractal.ocaml.adapter import LANGUAGE as OCAML
from fractal.php.adapter import LANGUAGE as PHP
from fractal.python.adapter import LANGUAGE as PYTHON
from fractal.ruby.adapter import LANGUAGE as RUBY
from fractal.rust.adapter import LANGUAGE as RUST
from fractal.scala.adapter import LANGUAGE as SCALA
from fractal.solidity.adapter import LANGUAGE as SOLIDITY
from fractal.swift.adapter import LANGUAGE as SWIFT
from fractal.typescript.adapter import LANGUAGE as TYPESCRIPT
from fractal.zig.adapter import LANGUAGE as ZIG

LANGUAGES: dict[str, Language] = {
    language.name: language
    for language in (PYTHON, TYPESCRIPT, RUBY, DART, LUA, PHP, RUST, GO, JAVA, KOTLIN, CSHARP,
                     ZIG, GLEAM, ELIXIR, SCALA, VUE, SVELTE, ASTRO, SWIFT, C, CPP,
                     HASKELL, CLOJURE, FSHARP, OCAML, GDSCRIPT, SOLIDITY, JULIA, FORTRAN, NIX)
}
_EXTENSIONS: dict[str, Language] = {}
for language in LANGUAGES.values():
    for extension in language.extensions:
        # Component scans also read .ts and .js; checked graphs still use TypeScript.
        _EXTENSIONS.setdefault(extension, language)


def for_extension(suffix: str) -> Language | None:
    return _EXTENSIONS.get(suffix)
