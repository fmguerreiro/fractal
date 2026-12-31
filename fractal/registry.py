"""Built-in file-language adapters."""

from __future__ import annotations

from fractal.csharp.adapter import LANGUAGE as CSHARP
from fractal.dart.adapter import LANGUAGE as DART
from fractal.go.adapter import LANGUAGE as GO
from fractal.java.adapter import LANGUAGE as JAVA
from fractal.kotlin.adapter import LANGUAGE as KOTLIN
from fractal.language import Language
from fractal.lua.adapter import LANGUAGE as LUA
from fractal.php.adapter import LANGUAGE as PHP
from fractal.python.adapter import LANGUAGE as PYTHON
from fractal.ruby.adapter import LANGUAGE as RUBY
from fractal.rust.adapter import LANGUAGE as RUST
from fractal.typescript.adapter import LANGUAGE as TYPESCRIPT

LANGUAGES: dict[str, Language] = {
    language.name: language
    for language in (PYTHON, TYPESCRIPT, RUBY, DART, LUA, PHP, RUST, GO, JAVA, KOTLIN, CSHARP)
}
_EXTENSIONS: dict[str, Language] = {
    extension: language
    for language in LANGUAGES.values()
    for extension in language.extensions
}


def for_extension(suffix: str) -> Language | None:
    return _EXTENSIONS.get(suffix)
