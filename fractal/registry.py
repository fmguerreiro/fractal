"""Built-in file-language adapters."""

from __future__ import annotations

from fractal.language import Language
from fractal.python.adapter import LANGUAGE as PYTHON
from fractal.ruby.adapter import LANGUAGE as RUBY
from fractal.typescript.adapter import LANGUAGE as TYPESCRIPT


LANGUAGES: dict[str, Language] = {
    language.name: language for language in (PYTHON, TYPESCRIPT, RUBY)
}
_EXTENSIONS: dict[str, Language] = {
    extension: language
    for language in LANGUAGES.values()
    for extension in language.extensions
}


def for_extension(suffix: str) -> Language | None:
    return _EXTENSIONS.get(suffix)
