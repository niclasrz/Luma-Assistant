"""Local mounted volumes and OS-reported usage. No privilege requests."""

import ctypes
import os
import plistlib
import shutil
import subprocess
import sys
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path

import psutil


def system_volume() -> Path:
    platform = sys.platform
    if platform == "darwin":
        return Path("/System/Volumes/Data")
    return Path(Path.home().anchor)


def volumes() -> list[Path]:
    roots = [system_volume()]
    windows = os.name == "nt"
    for disk in psutil.disk_partitions():
        path = Path(disk.mountpoint)
        if path in roots or "network" in disk.opts or disk.fstype.lower() in ("nfs", "smbfs", "cifs"):
            continue
        if sys.platform == "darwin" and (path.parent != Path("/Volumes") or path.name == "Recovery"):
            continue
        if windows and "fixed" not in disk.opts and "removable" not in disk.opts:
            continue
        roots.append(path)
    return roots


@dataclass(frozen=True)
class Usage:
    capacity: int
    used: int
    free: int
    snapshots: int | None = None
    important: int | None = None


def usage(path: Path) -> Usage:
    total, used, free = shutil.disk_usage(path)
    snapshots = important = None
    platform = sys.platform
    if platform == "darwin":
        try:
            data = subprocess.check_output(
                ["/usr/sbin/diskutil", "apfs", "listSnapshots", str(path), "-plist"],
                stderr=subprocess.DEVNULL, timeout=5,
            )
            entries = plistlib.loads(data).get("Snapshots")
            if isinstance(entries, list):
                snapshots = len(entries)
        except (OSError, subprocess.SubprocessError, plistlib.InvalidFileException, ValueError):
            pass
        try:
            foundation = import_module("Foundation")
            url = foundation.NSURL.fileURLWithPath_(str(path))
            ok, size, _ = url.getResourceValue_forKey_error_(
                None, foundation.NSURLVolumeAvailableCapacityForImportantUsageKey, None,
            )
            if ok and size is not None and int(size) >= free:
                important = int(size)
        except (ImportError, AttributeError, OSError, ValueError):
            pass
    return Usage(total, used, free, snapshots, important)


def allocated(path: str, info: os.stat_result) -> int | None:
    blocks = getattr(info, "st_blocks", None)
    if blocks is not None:
        return blocks * 512
    if os.name == "nt":
        from luma.maintenance.windows import _kernel

        size = _kernel().GetCompressedFileSizeW
        size.argtypes = (ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_uint32))
        size.restype = ctypes.c_uint32
        high = ctypes.c_uint32()
        native = import_module("ctypes")
        native.set_last_error(0)
        low = size(path, ctypes.byref(high))
        if low != 0xFFFFFFFF or not native.get_last_error():
            return (high.value << 32) | low
    return None
