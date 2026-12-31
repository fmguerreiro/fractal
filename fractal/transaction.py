"""Exclusive, crash-recoverable publication of checkout file changes."""

from __future__ import annotations

import base64
from contextlib import contextmanager
import errno
import fcntl
import json
import os
from pathlib import Path, PurePosixPath
import secrets
import stat
from collections.abc import Iterable
from typing import Any


Snapshot = dict[str, tuple[bytes, int]]


_LOCKS: dict[tuple[int, int], int] = {}
_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def _identity(fd: int) -> tuple[int, int]:
    info = os.fstat(fd)
    return info.st_dev, info.st_ino


def _sync_dir(path: Path) -> None:
    fd = os.open(path, _FLAGS)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _finish(journal: Path) -> None:
    journal.unlink()
    _sync_dir(journal.parent)


def _state_dir(root: Path) -> Path:
    # The journal is trusted only in a private directory outside the checkout.
    home = Path.home().resolve()
    if (home / '.local' / 'state' / 'fractal').resolve().is_relative_to(root.resolve()):
        raise ValueError('Transaction state directory must be outside the checkout')
    current = home
    for part in ('.local', 'state', 'fractal'):
        current = current / part
        try:
            current.mkdir(mode=0o700)
            _sync_dir(current.parent)
        except FileExistsError:
            pass
        info = current.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError(f'Unsafe transaction state directory: {current}')
    if stat.S_IMODE(current.stat().st_mode) & 0o077:
        raise ValueError(f'Transaction state directory is not private: {current}')
    if current.resolve().is_relative_to(root.resolve()):
        raise ValueError('Transaction state directory must be outside the checkout')
    return current


def _path(path: str) -> tuple[str, ...]:
    if not isinstance(path, str) or not path or '\\' in path or '\x00' in path:
        raise ValueError(f'Invalid checkout path: {path!r}')
    parts = PurePosixPath(path).parts
    if path.startswith('/') or any(p in ('.', '..') for p in parts) or '/'.join(parts) != path:
        raise ValueError(f'Invalid checkout path: {path!r}')
    return parts


def _parent(root_fd: int, path: str, create: bool = False) -> tuple[int, str]:
    parts = _path(path)
    fd = os.dup(root_fd)
    try:
        for part in parts[:-1]:
            try:
                child = os.open(part, _FLAGS, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    raise
                try:
                    os.mkdir(part, 0o777, dir_fd=fd)
                    os.fsync(fd)
                except FileExistsError:
                    pass
                child = os.open(part, _FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd, parts[-1]
    except BaseException:
        os.close(fd)
        raise


def _read(root_fd: int, path: str) -> tuple[bytes, int] | None:
    try:
        fd, name = _parent(root_fd, path)
    except FileNotFoundError:
        return None
    try:
        try:
            file_fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        except FileNotFoundError:
            return None
        try:
            info = os.fstat(file_fd)
            if not stat.S_ISREG(info.st_mode):
                raise ValueError(f'Not a regular file: {path}')
            with os.fdopen(file_fd, 'rb', closefd=False) as source:
                data = source.read()
            return data, stat.S_IMODE(info.st_mode)
        finally:
            os.close(file_fd)
    finally:
        os.close(fd)


def _encode(files: Snapshot) -> dict[str, list[str | int]]:
    result = {}
    for path, (data, mode) in files.items():
        _path(path)
        if not isinstance(data, bytes) or not isinstance(mode, int) or not 0 <= mode <= 0o7777:
            raise ValueError(f'Invalid file snapshot: {path}')
        result[path] = [base64.b64encode(data).decode('ascii'), mode]
    return result


def _decode(files: dict[str, Any]) -> Snapshot:
    result = {}
    try:
        for path, (data, mode) in files.items():
            _path(path)
            if not isinstance(mode, int) or not 0 <= mode <= 0o7777:
                raise ValueError(f'Invalid mode: {path}')
            result[path] = (base64.b64decode(data, validate=True), mode)
    except (ValueError, TypeError, KeyError) as exc:
        raise ValueError('Invalid transaction journal') from exc
    return result


def _missing_dirs(root_fd: int, paths: set[str]) -> list[str]:
    missing = set()
    for path in paths:
        parts = _path(path)[:-1]
        fd = os.dup(root_fd)
        try:
            for i, part in enumerate(parts):
                try:
                    child = os.open(part, _FLAGS, dir_fd=fd)
                except FileNotFoundError:
                    missing.update('/'.join(parts[:j]) for j in range(i + 1, len(parts) + 1))
                    break
                os.close(fd)
                fd = child
        finally:
            os.close(fd)
    return sorted(missing, key=lambda p: (p.count('/'), p))


def _remove_empty(root_fd: int, dirs: Iterable[str]) -> None:
    for path in sorted(dirs, key=lambda p: (-p.count('/'), p)):
        try:
            fd, name = _parent(root_fd, path)
        except FileNotFoundError:
            continue
        try:
            try:
                os.rmdir(name, dir_fd=fd)
                os.fsync(fd)
            except OSError as exc:
                if exc.errno not in (errno.ENOENT, errno.ENOTEMPTY, errno.EEXIST):
                    raise
        finally:
            os.close(fd)


def _dir_mode(root_fd: int, path: str) -> int | None:
    try:
        parent, name = _parent(root_fd, path)
    except FileNotFoundError:
        return None
    try:
        try:
            fd = os.open(name, _FLAGS, dir_fd=parent)
        except FileNotFoundError:
            return None
        try:
            return stat.S_IMODE(os.fstat(fd).st_mode)
        finally:
            os.close(fd)
    finally:
        os.close(parent)


def _restore_dirs(root_fd: int, directories: dict[str, int], temps: dict[str, str]) -> None:
    for path, mode in sorted(directories.items(), key=lambda item: (item[0].count('/'), item[0])):
        current = _dir_mode(root_fd, path)
        if current is not None:
            if current != mode:
                raise ValueError(f'Cannot recover modified directory: {path}')
            continue
        parent, name = _parent(root_fd, path)
        try:
            temp = temps[path]
            try:
                os.mkdir(temp, 0o700, dir_fd=parent)
            except FileExistsError:
                pass
            fd = os.open(temp, _FLAGS, dir_fd=parent)
            try:
                if os.listdir(fd):
                    raise ValueError(f'Transaction temporary directory was modified: {path}')
                os.fchmod(fd, mode)
                os.fsync(fd)
            finally:
                os.close(fd)
            os.rename(temp, name, src_dir_fd=parent, dst_dir_fd=parent)
            os.fsync(parent)
        finally:
            os.close(parent)


def _unlink(root_fd: int, path: str) -> None:
    try:
        fd, name = _parent(root_fd, path)
    except FileNotFoundError:
        return
    try:
        try:
            os.unlink(name, dir_fd=fd)
            os.fsync(fd)
        except FileNotFoundError:
            pass
    finally:
        os.close(fd)


def _write(root_fd: int, path: str, value: tuple[bytes, int], temp: str,
           expected: tuple[bytes, int] | None) -> None:
    fd, name = _parent(root_fd, path, create=True)
    try:
        file_fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
        try:
            data, mode = value
            with os.fdopen(file_fd, 'wb', closefd=False) as dest:
                dest.write(data)
                dest.flush()
            os.fchmod(file_fd, mode)
            os.fsync(file_fd)
        finally:
            os.close(file_fd)
        if expected is None:
            os.link(temp, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
            os.unlink(temp, dir_fd=fd)
        else:
            if _read(root_fd, path) != expected:
                raise ValueError(f'File changed during publication: {path}')
            os.replace(temp, name, src_dir_fd=fd, dst_dir_fd=fd)
        os.fsync(fd)
    finally:
        os.close(fd)


def _temp_path(path: str, temp: str) -> str:
    return '/'.join((*_path(path)[:-1], temp))


def _clear_temps(root_fd: int, before: Snapshot, after: Snapshot, temps: dict[str, str]) -> None:
    for path, temp in temps.items():
        temporary = _temp_path(path, temp)
        current = _read(root_fd, temporary)
        if current is None:
            continue
        data = current[0]
        options = [files[path][0] for files in (before, after) if path in files]
        if not any(option.startswith(data) for option in options):
            raise ValueError(f'Transaction temporary file was modified: {temporary}')
        _unlink(root_fd, temporary)


def _restore(root_fd: int, journal: Path, record: dict[str, Any]) -> None:
    before = _decode(record['before'])
    after = _decode(record['after'])
    temps = record['temps']
    paths = set(before) | set(after)
    if set(temps) != paths or any(not isinstance(t, str) or '/' in t or not t.startswith('.fractal-') for t in temps.values()):
        raise ValueError('Invalid transaction journal')
    for path in paths:
        current = _read(root_fd, path)
        if current != before.get(path) and current != after.get(path):
            raise ValueError(f'Cannot recover modified file: {path}')
    directories = record['pruned_dirs']
    for path, mode in directories.items():
        _path(path)
        current = _dir_mode(root_fd, path)
        if current is not None and current != mode:
            raise ValueError(f'Cannot recover modified directory: {path}')
    _clear_temps(root_fd, before, after, temps)
    dir_temps = record['dir_temps']
    if set(dir_temps) != set(directories) or any(
        not isinstance(t, str) or '/' in t or not t.startswith('.fractal-')
        for t in dir_temps.values()
    ):
        raise ValueError('Invalid transaction journal')
    _restore_dirs(root_fd, directories, dir_temps)
    for path in sorted(paths):
        current = _read(root_fd, path)
        expected = before.get(path)
        if current == expected:
            continue
        if current != after.get(path):
            raise ValueError(f'Cannot recover modified file: {path}')
        if expected is None:
            _unlink(root_fd, path)
        else:
            _write(root_fd, path, expected, temps[path], current)
    _remove_empty(root_fd, record['created_dirs'])
    _finish(journal)


@contextmanager
def locked(root: Path, *, recover: bool):
    """Lock a checkout until validation and publication have both completed."""
    root = Path(root)
    fd = os.open(root, _FLAGS)
    identity = _identity(fd)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError('Checkout is locked by another transaction') from exc
        state = _state_dir(root)
        journal = state / f'{identity[0]}-{identity[1]}.json'
        if journal.exists() or journal.is_symlink():
            if not recover:
                raise ValueError('Pending transaction recovery')
            info = journal.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                raise ValueError('Unsafe transaction journal')
            try:
                record = json.loads(journal.read_text())
                if record['checkout'] != str(root.resolve()):
                    raise ValueError('Recovery journal belongs to a different checkout path')
                _restore(fd, journal, record)
            except (KeyError, TypeError, json.JSONDecodeError) as exc:
                raise ValueError('Invalid transaction journal') from exc
        _LOCKS[identity] = fd
        try:
            yield
        finally:
            del _LOCKS[identity]
    finally:
        os.close(fd)


def publish(
    root: Path,
    before: dict[str, tuple[bytes, int]],
    after: dict[str, tuple[bytes, int]],
    *,
    prune: Iterable[str] = (),
) -> None:
    """Publish a snapshot, rolling back or leaving a recoverable journal on failure."""
    root = Path(root)
    check_fd = os.open(root, _FLAGS)
    try:
        identity = _identity(check_fd)
    finally:
        os.close(check_fd)
    if identity not in _LOCKS:
        raise ValueError('Checkout must be locked before publication')
    fd = _LOCKS[identity]
    encoded_before, encoded_after = _encode(before), _encode(after)
    paths = set(before) | set(after)
    for path in paths:
        if _read(fd, path) != before.get(path):
            raise ValueError(f'File changed before publication: {path}')
    created = _missing_dirs(fd, paths)
    directories = {}
    for path in prune:
        _path(path)
        mode = _dir_mode(fd, path)
        if mode is None:
            raise ValueError(f'Package directory is missing: {path}')
        directories[path] = mode
    token = secrets.token_hex(16)
    temps = {path: f'.fractal-{token}-{index}' for index, path in enumerate(sorted(paths))}
    dir_temps = {path: f'.fractal-{token}-dir-{index}' for index, path in enumerate(sorted(directories))}
    record = {'checkout': str(root.resolve()), 'before': encoded_before, 'after': encoded_after, 'temps': temps,
              'created_dirs': created, 'pruned_dirs': directories, 'dir_temps': dir_temps}
    state = _state_dir(root)
    journal = state / f'{identity[0]}-{identity[1]}.json'
    if journal.exists() or journal.is_symlink():
        raise ValueError('Pending transaction recovery')
    staging = state / f'.{token}.tmp'
    try:
        with staging.open('x', encoding='utf-8') as stream:
            os.chmod(staging, 0o600)
            json.dump(record, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(staging, journal)
        _sync_dir(state)
    finally:
        staging.unlink(missing_ok=True)
    try:
        for path in sorted(after):
            if before.get(path) != after[path]:
                _write(fd, path, after[path], temps[path], before.get(path))
        for path in sorted(set(before) - set(after)):
            if _read(fd, path) != before[path]:
                raise ValueError(f'File changed during publication: {path}')
            _unlink(fd, path)
        _remove_empty(fd, directories)
        for path in paths:
            if _read(fd, path) != after.get(path):
                raise ValueError(f'File changed during publication: {path}')
        _finish(journal)
    except BaseException:
        if journal.exists():
            _restore(fd, journal, record)
        raise
