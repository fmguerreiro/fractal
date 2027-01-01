"""Discover literal C and C++ includes with an isolated, sanitized preprocessor."""

from __future__ import annotations

import os
import posixpath
import re
import shutil
import subprocess
import tempfile
from pathlib import Path, PurePosixPath

from fractal.language import Discovery, FileRole, Language, Rewrite, ScanContext, is_owner


_EXTENSIONS = (".c", ".h", ".cc", ".cpp", ".cxx", ".C", ".hh", ".hpp", ".hxx")
_HEADERS = (".h", ".hh", ".hpp", ".hxx")
_CPP = (".cc", ".cpp", ".cxx", ".C", ".hh", ".hpp", ".hxx")
_INCLUDE = re.compile(rb'\s*#\s*include\s*(["<])([A-Za-z0-9_./+ -]+)([">])\s*$')
_DIRECTIVE = re.compile(rb'\s*#\s*([A-Za-z_][A-Za-z_0-9]*)\b')
_GUARD = re.compile(rb'\s*#\s*ifndef\s+([A-Za-z_][A-Za-z_0-9]*)\s*')
_SYSTEM = frozenset('''assert.h complex.h ctype.h errno.h fenv.h float.h inttypes.h iso646.h
limits.h locale.h math.h setjmp.h signal.h stdalign.h stdarg.h stdatomic.h stdbool.h stddef.h
stdint.h stdio.h stdlib.h stdnoreturn.h string.h tgmath.h threads.h time.h uchar.h wchar.h wctype.h
algorithm any array atomic barrier bit bitset charconv chrono codecvt compare concepts condition_variable
coroutine deque exception execution expected filesystem format forward_list fstream functional future
initializer_list iomanip ios iosfwd iostream istream iterator latch limits list locale map memory
memory_resource mutex new numbers numeric optional ostream queue random ranges ratio regex scoped_allocator
semaphore set shared_mutex source_location span sstream stack stdexcept stop_token streambuf string
string_view strstream syncstream system_error thread tuple typeindex typeinfo type_traits unordered_map
unordered_set utility valarray variant vector version cassert ccomplex cctype cerrno cfenv cfloat cinttypes
ciso646 climits clocale cmath csetjmp csignal cstdarg cstdbool cstddef cstdint cstdio cstdlib cstring
ctgmath ctime cuchar cwchar cwctype'''.split())


def classify(path: PurePosixPath) -> FileRole:
    owned = is_owner(path)
    return FileRole(owns=owned, eligible=owned and path.suffix in _HEADERS)


def _masked(source: bytes) -> bytes:
    # Reject alternate directive spellings, line splicing, and multiline raw strings.
    if source.startswith(b'\xef\xbb\xbf') or re.search(rb'\\[\r\n]|\?\?[=/\'()!<>-]|%:|(?:u8|u|U|L)?R"|\b_Pragma\b', source):
        raise ValueError("unsupported preprocessor construct")
    result = bytearray(source)
    i = 0
    while i < len(source):
        if source[i:i+2] == b'//':
            end = i + 2
            while end < len(source) and source[end] not in (10, 13):
                end += 1
            result[i:end] = b' ' * (end - i)
            i = end
        elif source[i:i+2] == b'/*':
            end = source.find(b'*/', i + 2)
            if end < 0:
                raise ValueError("unterminated comment")
            end += 2
            for j in range(i, end):
                if source[j] not in (10, 13):
                    result[j] = 32
            i = end
        elif source[i] in (34, 39):
            quote = source[i]
            i += 1
            while i < len(source) and source[i] != quote:
                if source[i] in (10, 13):
                    raise ValueError("unterminated string or character literal")
                i += 2 if source[i] == 92 else 1
            if i >= len(source):
                raise ValueError("unterminated string or character literal")
            i += 1
        else:
            i += 1
    return bytes(result)


def _references(file: str, source: bytes, inventory: set[str]):
    lines = _masked(source).splitlines(keepends=True)
    nonempty = [i for i, line in enumerate(lines) if line.strip()]
    guard_lines: set[int] = set()
    guard_name = None
    if len(nonempty) >= 3 and (guard := _GUARD.fullmatch(lines[nonempty[0]])):
        name = re.escape(guard.group(1))
        if (re.fullmatch(rb'\s*#\s*define\s+' + name + rb'\s*', lines[nonempty[1]])
                and re.fullmatch(rb'\s*#\s*endif\s*', lines[nonempty[-1]])):
            guard_lines = {nonempty[0], nonempty[1], nonempty[-1]}
            guard_name = guard.group(1)
    refs = []
    sanitized = [b'#pragma once\n'] if guard_lines else []
    offset = 0
    for index, line in enumerate(lines):
        number = index + 1
        directive = _DIRECTIVE.match(line)
        if index in guard_lines:
            pass
        elif directive:
            name = directive.group(1)
            if name == b'include':
                match = _INCLUDE.fullmatch(line.rstrip(b'\r\n'))
                if not match or (match.group(1), match.group(3)) not in ((b'"', b'"'), (b'<', b'>')):
                    raise ValueError(f"{file}:{number}: only literal includes are supported")
                include = match.group(2).decode('ascii')
                if match.group(1) == b'<':
                    if include not in _SYSTEM or any(p == include or p.endswith('/' + include) for p in inventory):
                        raise ValueError(f"{file}:{number}: unknown or shadowed system include: {include}")
                else:
                    target = posixpath.normpath(posixpath.join(posixpath.dirname(file), include))
                    if include.startswith('/') or target not in inventory:
                        raise ValueError(f"{file}:{number}: include outside source inventory or unresolved: {include}")
                    refs.append((target, include, offset + match.start(2), offset + match.end(2), number))
                    sanitized.append(b'#include "' + match.group(2) + b'"\n')
            elif name == b'pragma' and re.fullmatch(rb'\s*#\s*pragma\s+once\s*', line):
                sanitized.append(b'#pragma once\n')
            else:
                raise ValueError(f"{file}:{number}: unsupported preprocessor directive {name.decode()}")
        elif re.match(rb'\s*#', line):
            raise ValueError(f"{file}:{number}: unsupported preprocessor directive")
        offset += len(line)
    return refs, b''.join(sanitized), guard_name


def _scan(context: ScanContext):
    inventory = set(context.files)
    sanitized = {}
    references = {}
    diagnostics = []
    guards = {}
    for file in context.files:
        try:
            path = context.root / file
            if any(part.is_symlink() for part in (path, *list(path.parents)[:len(PurePosixPath(file).parts)-1])):
                raise ValueError('symbolic source path is unsupported')
            references[file], sanitized[file], guard = _references(file, path.read_bytes(), inventory)
            if guard is not None:
                if guard in guards:
                    raise ValueError(f'header guard also used by {guards[guard]}')
                guards[guard] = file
        except (OSError, ValueError) as error:
            diagnostics.append({'file': file, 'line': 1, 'reason': str(error)})
    if diagnostics:
        return references, diagnostics
    with tempfile.TemporaryDirectory(prefix='fractal-clang-') as directory:
        scratch = Path(directory)
        for file, source in sanitized.items():
            path = scratch / file
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(source)
        for file, refs in references.items():
            if not refs:
                continue
            cpp = file.endswith(_CPP)
            compiler_name = 'clang++' if cpp else 'clang'
            compiler = shutil.which(compiler_name)
            if compiler is None:
                diagnostics.append({'file': file, 'line': 1, 'reason': f'{compiler_name} is required'})
                continue
            try:
                result = subprocess.run([compiler, '--no-default-config', '-nostdinc', '-undef', '-E', '-H',
                                         '-fshow-skipped-includes', '-x', 'c++' if cpp else 'c',
                                         '-o', os.devnull, str(scratch / file)], cwd=scratch,
                                        env={'PATH': '/usr/bin:/bin', 'HOME': directory, 'TMPDIR': directory,
                                             'LC_ALL': 'C'}, capture_output=True, timeout=20)
                resolved = {os.path.normpath(match.group(1)) for line in result.stderr.decode('utf-8', 'replace').splitlines()
                            if (match := re.match(r'^\.+ (.+)$', line))}
                missing = [target for target, _, _, _, _ in refs if str(scratch / target) not in resolved]
                if result.returncode or missing:
                    diagnostics.append({'file': file, 'line': 1, 'reason': 'compiler could not resolve local includes'})
            except (OSError, subprocess.TimeoutExpired) as error:
                diagnostics.append({'file': file, 'line': 1, 'reason': f'compiler failed: {error}'})
    return references, diagnostics


def discover(context: ScanContext) -> Discovery:
    references, diagnostics = _scan(context)
    roots = dict.fromkeys(context.files, context.directory.relative_to(context.root).as_posix())
    edges = [{'from': file, 'to': target, 'rewriteable': True,
              'start': start, 'end': end, 'include': include}
             for file, refs in references.items() for target, include, start, end, _ in refs]
    return Discovery(roots, edges, diagnostics)


def rewrite(plan: Rewrite) -> None:
    if plan.discovery.diagnostics:
        raise ValueError(f"cannot rewrite includes: {plan.discovery.diagnostics[0]}")
    for edge in plan.discovery.edges:
        file, target, include = edge['from'], edge['to'], edge['include']
        new_file, new_target = plan.destination(file), plan.destination(target)
        if new_file != file or new_target != target:
            new_include = posixpath.relpath(new_target, posixpath.dirname(new_file) or '.')
            if new_include != include:
                plan.replace(file, edge['start'], edge['end'], new_include)


C = Language(name='c', extensions=_EXTENSIONS, discover=discover, classify=classify, rewrite=rewrite)
CPP = Language(name='cpp', extensions=_EXTENSIONS, discover=discover, classify=classify, rewrite=rewrite)
