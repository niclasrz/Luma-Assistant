"""Explicit local-folder grants, entry identity, and bounded safe inspection."""

import os
import stat
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path

from luma.maintenance import MaintenanceError
from luma.search.catalog import allowed_directory

Cancel = Callable[[], bool]
RECOVERY = ".Luma-Recovery-"
EXCLUDED_MAC = stat.UF_HIDDEN | stat.UF_IMMUTABLE | stat.SF_IMMUTABLE | stat.UF_APPEND | stat.SF_APPEND
EXCLUDED_WIN = 0x2 | 0x4 | 0x400 | 0x1000 | 0x40000 | 0x400000  # hidden, system, reparse, offline, recall
_CLOUD = ("onedrive", "dropbox", "google drive", "googledrive", "icloud", "cloudstorage", "mobile documents",
          "box", "box drive", "syncthing", "nextcloud", "sharepoint")
_TEMP = (".crdownload", ".download", ".part", ".partial", ".opdownload", ".tmp", ".temp", ".lock", ".filepart", ".aria2")
_INSTALLERS = {".app", ".exe", ".msi", ".pkg", ".dmg", ".iso", ".scr", ".dll", ".lnk", ".url", ".bat", ".ps1", ".cmd", ".sh"}
CATEGORIES = {
    "Images": frozenset([".jpg", ".jpeg", ".png", ".gif", ".bmp", ".svg", ".webp", ".avif", ".heic", ".heif", ".tif", ".tiff", ".ico", ".dng", ".raw"]),
    "Documents": frozenset([".pdf", ".txt", ".md", ".csv", ".doc", ".docx", ".odt", ".rtf", ".xls", ".xlsx", ".ods", ".ppt", ".pptx", ".pages", ".numbers", ".epub"]),
    "Archives": frozenset([".zip", ".tar", ".gz", ".bz2", ".xz", ".tgz", ".7z", ".rar", ".zst"]),
    "Videos": frozenset([".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm", ".wmv", ".mpeg", ".mpg"]),
    "Audio": frozenset([".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".aiff", ".wma"]),
}
SCREENSHOTS = "Screenshots"
# macOS names screenshots and recordings like this in English and German.
_SCREENSHOT_PREFIXES = ("screenshot ", "screen shot ", "screen recording ", "bildschirmfoto ", "bildschirmaufnahme ")
DESTINATIONS = frozenset((*CATEGORIES, SCREENSHOTS, "Other"))
MAX_ENTRIES = 1000
MAX_SCAN_SECONDS = 2.0
MIN_STABLE_SECONDS = 60


def key(name: str) -> str:
    from unicodedata import normalize

    return normalize("NFC", name).casefold()


def safe_name(name: str) -> bool:
    # Use portable path components even on a case-sensitive volume.
    from re import match
    from unicodedata import category

    return bool(
        name and name not in {".", ".."} and not name.endswith((" ", "."))
        and len(name.encode("utf-8", errors="surrogatepass")) <= 240
        and not any(category(c) in {"Cc", "Cf", "Cs"} or c in '<>:"/\\|?*' for c in name)
        and not match(r"(?i)(?:con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³])(?:\.|$)", name)
    )


def linked(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def cloud_path(path: Path) -> bool:
    names = (key(part) for part in path.parts)
    return any(name in _CLOUD or name.startswith(("onedrive ", "dropbox (", "icloud drive")) for name in names)


def cloud_item(path: Path) -> bool:
    if cloud_path(path):
        return True
    platform = sys.platform
    if platform == "darwin":
        foundation = import_module("Foundation")
        url = foundation.NSURL.fileURLWithPath_(str(path))
        ok, value, _ = url.getResourceValue_forKey_error_(None, foundation.NSURLIsUbiquitousItemKey, None)
        return not ok or bool(value)
    return False


def _private_directory(info: os.stat_result, device: int) -> None:
    if linked(info) or not stat.S_ISDIR(info.st_mode) or info.st_dev != device:
        raise MaintenanceError("Choose a regular folder on the approved local volume.")
    if os.name != "nt" and (info.st_uid != os.getuid() or info.st_mode & 0o022):
        raise MaintenanceError("Choose a folder writable only by your account.")
    if (getattr(info, "st_file_attributes", 0) & EXCLUDED_WIN
            or getattr(info, "st_flags", 0) & EXCLUDED_MAC):
        raise MaintenanceError("This folder is hidden, protected or cloud-backed.")


def _local_fixed(path: Path) -> bool:
    platform = sys.platform
    if platform != "win32":
        return True
    ctypes = import_module("ctypes")
    native = ctypes.WinDLL("kernel32", use_last_error=True)
    drive_type = native.GetDriveTypeW
    drive_type.argtypes, drive_type.restype = (ctypes.c_wchar_p,), ctypes.c_uint
    return bool(path.drive) and drive_type(path.anchor) == 3


@dataclass(frozen=True, slots=True)
class Scope:
    path: Path
    home: Path
    device: int
    inode: int

    @classmethod
    def grant(cls, selected: Path, home: Path | None = None) -> "Scope":
        # home is injectable for controlled test workspaces.
        boundary = (home or Path.home()).resolve(strict=True)
        path = selected.absolute()
        if path == boundary or not path.is_relative_to(boundary):
            raise MaintenanceError("Choose a specific folder inside your home directory.")
        if path.resolve(strict=True) != path or cloud_path(path) or not _local_fixed(path):
            raise MaintenanceError("Linked, redirected, cloud-backed and non-local folders are unavailable.")
        if home is None and not allowed_directory(path):
            raise MaintenanceError("Protected folders are outside the maintenance scope.")
        # Recheck all components below the consent boundary, including when a
        # previously allowed folder is used for recovery.
        info = path.lstat()
        scope = cls(path, boundary, info.st_dev, info.st_ino)
        scope.check()
        return scope

    def check(self) -> None:
        if self.path.resolve(strict=True) != self.path:
            raise MaintenanceError("The approved folder path changed. Choose it again.")
        if (self.home.lstat().st_dev != self.device or not self.path.is_relative_to(self.home)
                or self.path == self.home):
            raise MaintenanceError("The approved volume or home boundary changed.")
        for parent in (self.path, *self.path.parents):
            if parent == self.home:
                break
            _private_directory(parent.lstat(), self.device)
            if cloud_item(parent):
                raise MaintenanceError("Cloud-backed folders are excluded.")
        if self.path.lstat().st_ino != self.inode:
            raise MaintenanceError("The approved folder was replaced. Choose it again.")

    @property
    def identity(self) -> tuple[int, int]:
        return self.device, self.inode


@dataclass(frozen=True, slots=True)
class Identity:
    dev: int
    inode: int
    size: int
    mtime: int
    ctime: int

    @classmethod
    def from_stat(cls, item: os.stat_result, *, change_time: int | None = None) -> "Identity":
        if linked(item) or not stat.S_ISREG(item.st_mode) or item.st_nlink != 1 or not item.st_ino:
            raise MaintenanceError("The file is linked, replaced, or not a single regular file.")
        if os.name != "nt" and item.st_uid != os.getuid():
            raise MaintenanceError("The file is not owned by the current account.")
        if (getattr(item, "st_file_attributes", 0) & EXCLUDED_WIN
                or getattr(item, "st_flags", 0) & EXCLUDED_MAC):
            raise MaintenanceError("The file is hidden, protected or cloud-backed.")
        return cls(item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns,
                   item.st_ctime_ns if change_time is None else change_time)

    def same_file(self, other: "Identity") -> bool:
        # Rename can update ctime without changing content.
        return (self.dev, self.inode, self.size, self.mtime) == (other.dev, other.inode, other.size, other.mtime)


def identity_for_path(path: Path, info: os.stat_result) -> Identity:
    observed = Identity.from_stat(info)
    if os.name == "nt":
        from luma.maintenance.windows import identity_for_handle_path

        return identity_for_handle_path(path, observed)
    return observed


@dataclass(frozen=True, slots=True)
class Entry:
    name: str
    category: str
    identity: Identity
    allocated: int | None
    movable: bool


@dataclass(frozen=True, slots=True)
class Inventory:
    entries: tuple[Entry, ...]
    skipped: int
    incomplete: bool


def category(name: str) -> str:
    suffix = Path(name).suffix.casefold()
    found = next((label for label, endings in CATEGORIES.items() if suffix in endings), "Other")
    if found in ("Images", "Videos") and name.casefold().startswith(_SCREENSHOT_PREFIXES):
        return SCREENSHOTS
    return found


def check_cancel(cancelled: Cancel) -> None:
    if cancelled():
        raise InterruptedError


def entries(scope: Scope, cancelled: Cancel, now: float | None = None) -> Inventory:
    scope.check()
    cutoff = (time.time() if now is None else now) - MIN_STABLE_SECONDS
    deadline = time.monotonic() + MAX_SCAN_SECONDS
    found = []
    skipped = 0
    incomplete = False
    with os.scandir(scope.path) as listing:
        for index, item in enumerate(listing):
            check_cancel(cancelled)
            if index >= MAX_ENTRIES or time.monotonic() >= deadline:
                incomplete = True
                break
            name = item.name
            # "~$" marks an Office document's lock file while it is open.
            if name.startswith((".", "~$")) or not safe_name(name) or name.casefold().endswith(_TEMP):
                skipped += 1
                continue
            try:
                path = scope.path / name
                # Windows DirEntry.stat omits file identities and link counts.
                info = path.lstat()
                identity = identity_for_path(path, info)
                if identity.dev != scope.device or cloud_item(path):
                    raise MaintenanceError("Skipped unavailable or cloud-backed entry.")
                blocks = getattr(info, "st_blocks", None)
                found.append(Entry(
                    name, category(name), identity,
                    blocks * 512 if isinstance(blocks, int) else None,
                    info.st_mtime <= cutoff and Path(name).suffix.casefold() not in _INSTALLERS,
                ))
            except (OSError, MaintenanceError):
                skipped += 1
    scope.check()
    return Inventory(tuple(sorted(found, key=lambda entry: (-entry.identity.size, key(entry.name)))), skipped, incomplete)


def validate_relative(parts: tuple[str, ...]) -> tuple[str, ...]:
    if not 1 <= len(parts) <= 2 or not all(safe_name(part) for part in parts):
        raise MaintenanceError("The approved path is invalid.")
    if len(parts) == 2 and parts[0] not in DESTINATIONS:
        parent = parts[0]
        if not (parent.startswith(RECOVERY) and len(parent) == len(RECOVERY) + 32
                and all(c in "0123456789abcdef" for c in parent[len(RECOVERY):])):
            raise MaintenanceError("The destination is outside the approved folder.")
    if parts[-1].startswith("."):
        raise MaintenanceError("Hidden files cannot be moved.")
    return parts


def components(scope: Scope, relative: tuple[str, ...]) -> Iterator[Path]:
    validate_relative(relative)
    path = scope.path
    for element in relative:
        path /= element
        yield path
