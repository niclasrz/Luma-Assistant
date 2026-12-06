"""Win32 handles pin folders and rename the verified file without replacement."""

import ctypes
import os
from contextlib import ExitStack, contextmanager
from ctypes import wintypes
from functools import cache
from importlib import import_module
from pathlib import Path

from luma.maintenance import MaintenanceError
from luma.maintenance.native import (
    DirectoryId,
    Relative,
    _verify_directory,
    directory_id,
)
from luma.maintenance.scope import Identity, Scope, cloud_item, components

_READ_ATTRIBUTES = 0x80
_READ = 0x80000000
_DELETE = 0x10000
_SHARE_READ = 1
_SHARE_WRITE = 2
_SHARE_DELETE = 4
_OPEN_EXISTING = 3
_OPEN_REPARSE_POINT = 0x00200000
_BACKUP_SEMANTICS = 0x02000000
_FILE_BASIC_INFO = 0
_FILE_RENAME_INFO = 3


class _BasicInfo(ctypes.Structure):
    _fields_ = [
        ("creation", ctypes.c_int64), ("access", ctypes.c_int64), ("write", ctypes.c_int64),
        ("change", ctypes.c_int64), ("attributes", wintypes.DWORD),
    ]


class _RenameInfo(ctypes.Structure):
    _fields_ = [
        ("flags", wintypes.DWORD), ("root", wintypes.HANDLE), ("length", wintypes.DWORD), ("name", wintypes.WCHAR * 1),
    ]


@cache
def _kernel():
    library = import_module("ctypes").WinDLL("kernel32", use_last_error=True)
    library.CreateFileW.argtypes = (
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    )
    library.CreateFileW.restype = wintypes.HANDLE
    library.CloseHandle.argtypes = (wintypes.HANDLE,)
    library.CloseHandle.restype = wintypes.BOOL
    library.GetFileInformationByHandleEx.argtypes = (
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
    )
    library.GetFileInformationByHandleEx.restype = wintypes.BOOL
    library.SetFileInformationByHandle.argtypes = (
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
    )
    library.SetFileInformationByHandle.restype = wintypes.BOOL
    return library


def _open(path: Path, access: int, share: int, directory: bool = False) -> int:
    flags = _OPEN_REPARSE_POINT | (_BACKUP_SEMANTICS if directory else 0)
    handle = _kernel().CreateFileW(str(path), access, share, None, _OPEN_EXISTING, flags, None)
    if not handle or handle == ctypes.c_void_p(-1).value:
        raise import_module("ctypes").WinError()
    return handle


@contextmanager
def _directory(scope: Scope, path: Path, expected: DirectoryId):
    msvcrt = import_module("msvcrt")
    handle = _open(path, _READ_ATTRIBUTES, _SHARE_READ | _SHARE_WRITE, directory=True)
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY)
    except OSError:
        _kernel().CloseHandle(handle)
        raise
    try:
        _verify_directory(scope, path, os.fstat(fd), expected)
        yield handle
    finally:
        os.close(fd)


def _pin(scope: Scope, handles: ExitStack) -> None:
    # Each path component is pinned without FILE_SHARE_DELETE until the
    # operation ends. A final-component reparse flag alone is insufficient.
    for path in reversed((scope.path, *scope.path.parents)):
        if not path.is_relative_to(scope.home):
            continue
        info = path.lstat()
        identity = scope.identity if path == scope.path else (info.st_dev, info.st_ino)
        handles.enter_context(_directory(scope, path, identity))
    scope.check()


def _identity(handle: int, fd: int) -> Identity:
    # CPython on Windows can report creation time for path stat and change
    # time for handle stat. Use the same native change time for both checks.
    basic = _BasicInfo()
    if not _kernel().GetFileInformationByHandleEx(handle, _FILE_BASIC_INFO, ctypes.byref(basic), ctypes.sizeof(basic)):
        raise import_module("ctypes").WinError()
    return Identity.from_stat(os.fstat(fd), change_time=basic.change)


@contextmanager
def _file(path: Path, permissions: int, share: int):
    msvcrt = import_module("msvcrt")
    handle = _open(path, permissions | _READ_ATTRIBUTES, share)
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | getattr(os, "O_BINARY", 0))
    except OSError:
        _kernel().CloseHandle(handle)
        raise
    try:
        yield handle, fd
    finally:
        os.close(fd)


def identity_for_handle_path(path: Path, observed: Identity) -> Identity:
    with _file(path, 0, _SHARE_READ | _SHARE_WRITE | _SHARE_DELETE) as (handle, fd):
        actual = _identity(handle, fd)
        if not actual.same_file(observed):
            raise MaintenanceError("The selected file changed while inspecting its metadata.")
        return actual


@contextmanager
def _source(path: Path, expected: Identity, permissions: int):
    with _file(path, permissions, _SHARE_READ) as (handle, fd):
        if _identity(handle, fd) != expected:
            raise MaintenanceError("The selected file changed before the operation.")
        yield handle, fd


@contextmanager
def read_handle(scope: Scope, name: str, expected: Identity):
    with ExitStack() as handles:
        _pin(scope, handles)
        path = scope.path / name
        with _source(path, expected, _READ) as (handle, fd), open(fd, "rb", closefd=False) as stream:
            yield stream
            if _identity(handle, fd) != expected:
                raise MaintenanceError("A file changed during hashing.")


def create_directory(scope: Scope, name: str) -> DirectoryId:
    with ExitStack() as handles:
        _pin(scope, handles)
        path = scope.path / name
        path.mkdir()
        return directory_id(scope, path)


def move_handle(
    scope: Scope, source: Relative, target: Relative, expected: Identity, dirs: dict[str, DirectoryId],
    *, target_scope: Scope | None = None,
) -> None:
    destination = target_scope or scope
    paths, targets = tuple(components(scope, source)), tuple(components(destination, target))
    with ExitStack() as handles:
        _pin(scope, handles)
        if destination != scope:
            _pin(destination, handles)
        if len(paths) == 2:
            handles.enter_context(_directory(scope, paths[0], dirs[source[0]]))
        if len(targets) == 2:
            handles.enter_context(_directory(destination, targets[0], dirs[target[0]]))
        if cloud_item(paths[-1]):
            raise MaintenanceError("The selected file is cloud-backed.")
        handle, _ = handles.enter_context(_source(paths[-1], expected, _DELETE))
        # The full destination is safe to resolve while its directories are pinned.
        name = str(targets[-1]).encode("utf-16-le")
        buffer = ctypes.create_string_buffer(max(ctypes.sizeof(_RenameInfo), _RenameInfo.name.offset + len(name) + 2))
        change = _RenameInfo.from_buffer(buffer)
        change.flags, change.root, change.length = 0, None, len(name)  # ReplaceIfExists = FALSE.
        ctypes.memmove(ctypes.addressof(buffer) + _RenameInfo.name.offset, name, len(name))
        if not _kernel().SetFileInformationByHandle(handle, _FILE_RENAME_INFO, buffer, len(buffer)):
            raise import_module("ctypes").WinError()
