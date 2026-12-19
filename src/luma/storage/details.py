"""Immutable descriptions for the cleanup review and its local report."""

import ctypes
import sys
from datetime import datetime
from functools import lru_cache
from importlib import import_module
from pathlib import Path

from luma.maintenance.plans import Plan
from luma.storage.history import BIN, Item
from luma.storage.policy import REASONS, RISKS, Reason, Risk
from luma.storage.query import File


@lru_cache(maxsize=128)
def _handler(suffix: str) -> str:
    # Query by extension only. A registered opener is not proof of authorship.
    try:
        if suffix and sys.platform == "darwin":
            kit = import_module("AppKit")
            kind = kit.UTType.typeWithFilenameExtension_(suffix[1:])
            app = kit.NSWorkspace.sharedWorkspace().URLForApplicationToOpenContentType_(kind) if kind else None
            if app:
                return Path(str(app.path())).stem + " (default opener)"
        elif suffix and sys.platform == "win32":
            assoc = import_module("ctypes").windll.shlwapi.AssocQueryStringW
            length = ctypes.c_uint32(512)
            buffer = ctypes.create_unicode_buffer(length.value)
            if assoc(0, 4, suffix, None, buffer, ctypes.byref(length)) == 0 and buffer.value:
                return buffer.value + " (default opener)"
    except (ImportError, AttributeError, OSError, ValueError, RuntimeError):
        pass
    return "Unknown"


def associated(path: Path) -> str:
    folder = path.parent.as_posix().casefold() + "/"
    for key, name in (("/caches/pip/", "pip"), ("/caches/uv/", "uv"), ("/caches/homebrew/", "Homebrew"),
                      ("/appdata/local/pip/cache/", "pip"), ("/appdata/local/uv/cache/", "uv"),
                      ("/deriveddata/", "Xcode")):
        if key in folder:
            return name + " (folder association)"
    return _handler(path.suffix.casefold())


def modified(stamp: int) -> str:
    try:
        return datetime.fromtimestamp(stamp / 1e9).astimezone().isoformat(sep=" ", timespec="seconds")
    except (ValueError, OSError, OverflowError):
        return "Unavailable"


def describe(entry: File) -> Item:
    regeneration = {
        Reason.PACKAGE: "Usually downloadable again if the package is still available.",
        Reason.CACHE: "May be rebuilt by the owning app.",
        Reason.LOG: "Historical log events cannot be regenerated.",
        Reason.INSTALLER: "A new download may be available from the publisher.",
    }.get(entry.reason, "Unknown. Keep a backup if the file matters.")
    reason = REASONS[entry.reason]
    if entry.digest:
        reason += f" Content matches another file in group {entry.digest[:12]}. Keep a copy."
    return Item(str(entry.path), entry.size, entry.allocated, modified(entry.modified), associated(entry.path),
                reason, RISKS[entry.risk], regeneration, BIN, entry.eligible)


def recovery_items(plan: Plan) -> tuple[Item, ...]:
    items = []
    for step in plan.steps:
        path = plan.scope.path.joinpath(*step.source)
        reason = (f"Duplicate. Keeping {step.retained[0]}." if step.retained
                  else "Selected for recovery staging. Moving this file can break links.")
        items.append(Item(str(path), step.identity.size, None, modified(step.identity.mtime), associated(path),
                          reason, RISKS[Risk.REVIEW], "Unknown. Keep a backup if the file matters.",
                          str(plan.scope.path.joinpath(*step.destination))))
    return tuple(items)
