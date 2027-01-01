"""Read Swift's compiler-produced index without running project tooling."""

from __future__ import annotations

import ctypes
import json
import subprocess
from collections import defaultdict
from pathlib import Path


class _String(ctypes.Structure):
    _fields_ = [('data', ctypes.c_void_p), ('length', ctypes.c_size_t)]

    def text(self):
        return ctypes.string_at(self.data, self.length).decode('utf-8')


_PTR = ctypes.c_void_p
_CALLBACK = ctypes.CFUNCTYPE(ctypes.c_bool, _PTR, _PTR)
_UNIT_CALLBACK = ctypes.CFUNCTYPE(ctypes.c_bool, _PTR, _String)


def library_path() -> Path:
    try:
        info = subprocess.run(['swiftc', '-print-target-info'], check=True, capture_output=True,
                              text=True, timeout=30)
        libdir = Path(json.loads(info.stdout)['paths']['runtimeResourcePath']).parent
        return next(path for path in (libdir / 'libIndexStore.dylib', libdir / 'libIndexStore.so')
                    if path.is_file())
    except (OSError, ValueError, KeyError, TypeError, StopIteration, subprocess.SubprocessError) as error:
        raise ValueError(f'Swift index store library unavailable: {error}') from error


def _library():
    try:
        lib = ctypes.CDLL(str(library_path()))
    except OSError as error:
        raise ValueError(f'Swift index store library unavailable: {error}') from error
    signatures = {
        'store_create': (_PTR, [ctypes.c_char_p, ctypes.POINTER(_PTR)]),
        'store_dispose': (None, [_PTR]),
        'store_units_apply_f': (ctypes.c_bool, [_PTR, ctypes.c_uint, _PTR, _UNIT_CALLBACK]),
        'unit_reader_create': (_PTR, [_PTR, ctypes.c_char_p, ctypes.POINTER(_PTR)]),
        'unit_reader_dispose': (None, [_PTR]),
        'unit_reader_dependencies_apply_f': (ctypes.c_bool, [_PTR, _PTR, _CALLBACK]),
        'unit_dependency_get_kind': (ctypes.c_int, [_PTR]),
        'unit_dependency_get_filepath': (_String, [_PTR]),
        'unit_dependency_get_name': (_String, [_PTR]),
        'record_reader_create': (_PTR, [_PTR, ctypes.c_char_p, ctypes.POINTER(_PTR)]),
        'record_reader_dispose': (None, [_PTR]),
        'record_reader_occurrences_apply_f': (ctypes.c_bool, [_PTR, _PTR, _CALLBACK]),
        'occurrence_get_roles': (ctypes.c_uint64, [_PTR]),
        'occurrence_get_symbol': (_PTR, [_PTR]),
        'occurrence_get_line_col': (None, [_PTR, ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint)]),
        'symbol_get_usr': (_String, [_PTR]),
    }
    try:
        for name, (result, arguments) in signatures.items():
            function = getattr(lib, 'indexstore_' + name)
            function.restype, function.argtypes = result, arguments
    except AttributeError as error:
        raise ValueError(f'unsupported Swift index store API: {error}') from error
    return lib


def read_index(index: Path, root: Path, sources: set[str]):
    lib = _library()
    error = _PTR()
    store = lib.indexstore_store_create(str(index).encode(), ctypes.byref(error))
    if not store:
        raise ValueError('cannot open Swift compiler index')
    records = set()
    units = []
    @_UNIT_CALLBACK
    def collect_unit(_, name):
        units.append(name.text())
        return True
    try:
        if not lib.indexstore_store_units_apply_f(store, 1, None, collect_unit):
            raise ValueError('cannot read Swift compiler index units')
        for name in units:
            unit = lib.indexstore_unit_reader_create(store, name.encode(), ctypes.byref(error))
            if not unit:
                raise ValueError('cannot read Swift compiler index unit')
            @_CALLBACK
            def collect_record(_, dep):
                if lib.indexstore_unit_dependency_get_kind(dep) == 2:
                    path = lib.indexstore_unit_dependency_get_filepath(dep).text()
                    try:
                        file = Path(path).relative_to(root).as_posix()
                    except ValueError:
                        return True
                    if file in sources:
                        records.add((file, lib.indexstore_unit_dependency_get_name(dep).text()))
                return True
            try:
                if not lib.indexstore_unit_reader_dependencies_apply_f(unit, None, collect_record):
                    raise ValueError('cannot read Swift compiler index dependencies')
            finally:
                lib.indexstore_unit_reader_dispose(unit)
        occurrences = set()
        for file, name in sorted(records):
            record = lib.indexstore_record_reader_create(store, name.encode(), ctypes.byref(error))
            if not record:
                raise ValueError('cannot read Swift compiler index record')
            @_CALLBACK
            def collect_occurrence(_, occurrence):
                roles = lib.indexstore_occurrence_get_roles(occurrence)
                if roles & 7:
                    symbol = lib.indexstore_occurrence_get_symbol(occurrence)
                    usr = lib.indexstore_symbol_get_usr(symbol).text()
                    line, column = ctypes.c_uint(), ctypes.c_uint()
                    lib.indexstore_occurrence_get_line_col(occurrence, ctypes.byref(line), ctypes.byref(column))
                    occurrences.add((file, line.value, column.value, usr, roles & 7))
                return True
            try:
                if not lib.indexstore_record_reader_occurrences_apply_f(record, None, collect_occurrence):
                    raise ValueError('cannot read Swift compiler index occurrences')
            finally:
                lib.indexstore_record_reader_dispose(record)
        if {file for file, _ in records} != sources:
            raise ValueError(f'Swift compiler index is missing source files: {sorted(sources - {file for file, _ in records})}')
        definitions = defaultdict(set)
        for file, line, col, usr, roles in occurrences:
            if roles & 3:
                definitions[usr].add((file, line, col))
        if any(len(locations) != 1 for locations in definitions.values()):
            raise ValueError('ambiguous Swift declaration identity')
        references = set()
        for file, line, col, usr, roles in occurrences:
            if roles & 4 and usr in definitions:
                target, target_line, target_col = next(iter(definitions[usr]))
                references.add((file, target, line, col, usr, target_line, target_col))
        return sorted(references), sorted(occurrences)
    finally:
        lib.indexstore_store_dispose(store)
