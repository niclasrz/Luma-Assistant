"""Rename one approved, indexed file after the user confirms the new name."""

import ctypes
import os
import re
import sqlite3
import stat
import sys
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from luma.search.catalog import initialize_catalog

_RENAME_EXCL = 0x00000004
_RESERVED_NAME = re.compile(r"(?:CON|PRN|AUX|NUL|COM[0-9¹²³]|LPT[0-9¹²³])(?:\.|$)", re.IGNORECASE)


class FileChangeError(ValueError):
    """The confirmed edit can no longer be performed."""


def _identity(info: os.stat_result) -> tuple[int, int, int, int]:
    if not stat.S_ISREG(info.st_mode):
        raise FileChangeError("Choose an indexed regular file.")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


@dataclass(frozen=True, slots=True)
class IndexedRename:
    source: Path
    new_stem: str
    identity: tuple[int, int, int, int]

    @property
    def destination(self) -> Path:
        name = self.new_stem + self.source.suffix
        if (
            not self.new_stem or self.new_stem.startswith((".", " ")) or self.new_stem.endswith((".", " "))
            or len(name.encode("utf-8")) > 240 or any(ord(char) < 32 or char in '<>:"/\\|?*' for char in name)
            or _RESERVED_NAME.match(name)
        ):
            raise FileChangeError("Choose a valid filename without separators or reserved names.")
        if name == self.source.name:
            raise FileChangeError("Enter a different name.")
        return self.source.with_name(name)

    @classmethod
    def prepare(cls, source: Path, new_stem: str) -> "IndexedRename":
        proposal = cls(source, new_stem, _identity(source.lstat()))
        destination = proposal.destination
        if destination.exists() or destination.is_symlink():
            raise FileChangeError("That name is already in use in this folder.")
        return proposal


def _rename_without_overwriting(proposal: IndexedRename, destination: Path) -> None:
    source = proposal.source
    if sys.platform == "win32":
        if _identity(source.lstat()) != proposal.identity:
            raise FileChangeError("The file changed. Choose it again before renaming.")
        source.rename(destination)  # On Windows, rename fails if the destination exists.
        return
    if sys.platform != "darwin":
        raise FileChangeError("File renaming is available on macOS and Windows.")
    handle = os.open(source.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if _identity(os.stat(source.name, dir_fd=handle, follow_symlinks=False)) != proposal.identity:
            raise FileChangeError("The file changed. Choose it again before renaming.")
        rename = ctypes.CDLL(None, use_errno=True).renameatx_np
        rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
        rename.restype = ctypes.c_int
        if rename(handle, os.fsencode(source.name), handle, os.fsencode(destination.name), _RENAME_EXCL):
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error))
    finally:
        os.close(handle)


def rename_indexed_file(
    proposal: IndexedRename, index: Path, stop_requested: Callable[[], bool] | None = None,
) -> Path:
    destination = proposal.destination
    source = proposal.source
    initialize_catalog(index)
    with closing(sqlite3.connect(index, timeout=0.25)) as db:
        # Serialize this final scope check with index configuration and revocation.
        db.execute("BEGIN IMMEDIATE")
        approved = db.execute(
            "SELECT f.parent FROM files f JOIN folders approved ON f.root=approved.path WHERE f.path=?",
            (str(source),),
        ).fetchone()
        if approved != (str(source.parent),) or source.resolve(strict=True) != source:
            raise FileChangeError("This file is no longer available in the approved index.")
        if stop_requested is not None and stop_requested():
            raise InterruptedError("File rename cancelled.")
        try:
            _rename_without_overwriting(proposal, destination)
        except FileExistsError as error:
            raise FileChangeError("That name is already in use in this folder.") from error
    return destination
