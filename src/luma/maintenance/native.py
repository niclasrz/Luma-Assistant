"""Conservative, same-volume, no-replacement file operations."""

import ctypes
import os
import sys
from contextlib import ExitStack, contextmanager
from importlib import import_module
from pathlib import Path

from luma.maintenance import MaintenanceError
from luma.maintenance.scope import (
    Identity,
    Scope,
    _private_directory,
    cloud_item,
    components,
    identity_for_path,
)

DirectoryId = tuple[int, int]
Relative = tuple[str, ...]


def directory_id(scope: Scope, parent: Path) -> DirectoryId:
    info = parent.lstat()
    _private_directory(info, scope.device)
    if cloud_item(parent):
        raise MaintenanceError("A destination folder is cloud-backed.")
    return info.st_dev, info.st_ino


def file_id(scope: Scope, parts: Relative) -> Identity:
    paths = tuple(components(scope, parts))
    for parent in paths[:-1]:
        directory_id(scope, parent)
    path = paths[-1]
    identity = identity_for_path(path, path.lstat())
    if cloud_item(path):
        raise MaintenanceError("A selected file is cloud-backed.")
    if identity.dev != scope.device:
        raise MaintenanceError("The file changed volumes.")
    return identity


def _verify_directory(scope: Scope, path: Path, info: os.stat_result, expected: DirectoryId) -> None:
    _private_directory(info, scope.device)
    if (info.st_dev, info.st_ino) != expected or directory_id(scope, path) != expected:
        raise MaintenanceError("A selected folder changed after the preview.")


@contextmanager
def read_file(scope: Scope, parts: Relative, expected: Identity):
    if len(parts) != 1:
        raise MaintenanceError("Duplicate inspection is limited to files at the top of the selected folder.")
    scope.check()
    paths = tuple(components(scope, parts))
    if cloud_item(paths[-1]):
        raise MaintenanceError("The file is cloud-backed.")
    if os.name == "nt":
        from luma.maintenance.windows import read_handle

        with read_handle(scope, parts[0], expected) as stream:
            yield stream
        return
    with ExitStack() as handles:
        root = os.open(scope.path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        handles.callback(os.close, root)
        _verify_directory(scope, scope.path, os.fstat(root), scope.identity)
        descriptor = os.open(parts[0], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=root)
        with os.fdopen(descriptor, "rb") as stream:
            if Identity.from_stat(os.fstat(stream.fileno())) != expected:
                raise MaintenanceError("A file changed before hashing.")
            yield stream
            if Identity.from_stat(os.fstat(stream.fileno())) != expected or file_id(scope, parts) != expected:
                raise MaintenanceError("A file changed during hashing.")


def prepare_directory(scope: Scope, name: str, expected: DirectoryId | None) -> DirectoryId:
    # The name is validated by components before creation.
    path = next(components(scope, (name, "entry")))
    scope.check()
    if expected is not None:
        if directory_id(scope, path) != expected:
            raise MaintenanceError("The destination folder changed after the preview.")
        return expected
    if os.name == "nt":
        from luma.maintenance.windows import create_directory

        return create_directory(scope, name)
    root = os.open(scope.path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _verify_directory(scope, scope.path, os.fstat(root), scope.identity)
        os.mkdir(name, mode=0o700, dir_fd=root)
        return directory_id(scope, path)
    finally:
        os.close(root)


def move(
    scope: Scope, source: Relative, target: Relative, expected: Identity, dirs: dict[str, DirectoryId],
    *, target_scope: Scope | None = None,
) -> None:
    scope.check()
    destination = target_scope or scope
    destination.check()
    if destination.device != scope.device:
        raise MaintenanceError("Choose a destination on the same local volume.")
    if file_id(scope, source) != expected:
        raise MaintenanceError("The selected file changed after the preview.")
    platform = sys.platform
    if platform == "win32":
        from luma.maintenance.windows import move_handle

        move_handle(scope, source, target, expected, dirs, target_scope=destination)
        return
    if platform != "darwin":
        raise MaintenanceError("Safe moves are available on macOS and Windows.")
    fcntl = import_module("fcntl")
    posix = import_module("os")
    directory_flags = os.O_RDONLY | posix.O_DIRECTORY | posix.O_NOFOLLOW
    source_flags = os.O_RDONLY | posix.O_NOFOLLOW | posix.O_NONBLOCK

    def parent(anchor: Scope, parts: Relative, root: int, handles: ExitStack) -> int:
        paths = tuple(components(anchor, parts))
        if len(parts) == 1:
            return root
        fd = os.open(parts[0], directory_flags, dir_fd=root)
        handles.callback(os.close, fd)
        _verify_directory(anchor, paths[0], os.fstat(fd), dirs[parts[0]])
        return fd

    with ExitStack() as handles:
        root = os.open(scope.path, directory_flags)
        handles.callback(os.close, root)
        _verify_directory(scope, scope.path, os.fstat(root), scope.identity)
        target_root = root
        if destination != scope:
            target_root = os.open(destination.path, directory_flags)
            handles.callback(os.close, target_root)
            _verify_directory(destination, destination.path, os.fstat(target_root), destination.identity)
        begin = parent(scope, source, root, handles)
        end = parent(destination, target, target_root, handles)
        descriptor = os.open(source[-1], source_flags, dir_fd=begin)
        handles.callback(os.close, descriptor)
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if (Identity.from_stat(os.fstat(descriptor)) != expected
                or Identity.from_stat(os.stat(source[-1], dir_fd=begin, follow_symlinks=False)) != expected):
            raise MaintenanceError("The selected file changed before the move.")
        rename = ctypes.CDLL(None, use_errno=True).renameatx_np
        rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
        rename.restype = ctypes.c_int
        if rename(begin, os.fsencode(source[-1]), end, os.fsencode(target[-1]), 0x00000004):  # RENAME_EXCL
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error))
