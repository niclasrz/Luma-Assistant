"""Disjoint accounting categories and independent, conservative review rules."""

import os
import re
from enum import IntEnum, auto
from pathlib import Path

from luma.maintenance.scope import (
    CATEGORIES,
    EXCLUDED_MAC,
    EXCLUDED_WIN,
    cloud_path,
    safe_name,
)


class Category(IntEnum):
    APPS = auto()
    DOCUMENTS = auto()
    DOWNLOADS = auto()
    PHOTOS = auto()
    AUDIO = auto()
    ARCHIVES = auto()
    CACHES = auto()
    BROWSER = auto()
    LOGS = auto()
    TEMP = auto()
    DEVELOPER = auto()
    MODELS = auto()
    ENV = auto()
    DOCKER = auto()
    BACKUPS = auto()
    TRASH = auto()
    SYSTEM = auto()
    SHARED = auto()
    APP_DATA = auto()
    OTHER = auto()


LABELS = dict(zip(Category, (
    "Applications", "Documents", "Downloads", "Photos & video", "Music & audio",
    "Archives & installers", "Application caches", "Browser caches", "Logs",
    "Temporary files", "Developer files", "Local AI models", "Virtual environments",
    "Docker", "Local backups", "Trash" if os.name != "nt" else "Recycle Bin",
    "System files", "Shared files", "Application data", "Unclassified",
), strict=True))
SYSTEM_DATA = (Category.CACHES, Category.BROWSER, Category.LOGS, Category.TEMP,
               Category.DEVELOPER, Category.ENV, Category.DOCKER, Category.BACKUPS, Category.APP_DATA)


class Risk(IntEnum):
    SAFE = auto()
    REVIEW = auto()
    PROTECTED = auto()
    PERMISSION = auto()
    BUSY = auto()


RISKS = {
    Risk.SAFE: "Safe to review for cleanup",
    Risk.REVIEW: "Requires additional review",
    Risk.PROTECTED: "Protected or system-managed",
    Risk.PERMISSION: "Permission required",
    Risk.BUSY: "Currently in use",
}


class Reason(IntEnum):
    MANAGED = auto()
    PERSONAL = auto()
    INSTALLER = auto()
    DOWNLOAD = auto()
    PACKAGE = auto()
    LOG = auto()
    TEMP = auto()
    DERIVED = auto()
    DEPENDENCY = auto()
    BUILD = auto()
    ENV = auto()
    MODEL = auto()
    LINK = auto()
    CACHE = auto()
    OPEN = auto()
    DENIED = auto()


REASONS = dict(zip(Reason, (
    "Outside the cleanup scope. Use the owning app or system settings.",
    "Personal file. Moving it can break links or remove your only copy.",
    "Installer over 90 days old. You may need to download it again.",
    "Download over 100 MB and 90 days old. Check for another copy.",
    "Old package cache. A future install may need to download it again.",
    "Rotated log over 30 days old. Earlier diagnostics will be lost.",
    "Old temporary file. Check the creating app for recovery data.",
    "Old Xcode DerivedData. Clean through Xcode after closing projects.",
    "Old dependencies. Check the project and lockfile before rebuilding.",
    "Old build output. Check the project for unique artifacts.",
    "Older environment files. Confirm which projects still use this interpreter.",
    "Model weights. Modification time cannot establish use. Check the model manager.",
    "Multiple hard links share this allocation. Only one name is counted.",
    "Old cache entry. The app may need to rebuild or download it.",
    "An application has this file open. Close it and refresh.",
    "Metadata or ownership could not be verified.",
), strict=True))
INSTALLERS = {".pkg", ".dmg", ".iso", ".msi", ".msix", ".exe", ".mpkg"}
WEIGHTS = {".gguf", ".safetensors", ".onnx", ".ggml", ".ckpt", ".pt", ".pth", ".mlmodel"}
ORDINARY = (set().union(*CATEGORIES.values()) | INSTALLERS | {".wav", ".mov"}) - WEIGHTS
ROTATED = re.compile(r"\.(?:log\.\d+(?:\.gz)?|log\.old|\d+\.log(?:\.gz)?)$")
PRIVATE = re.compile(r"password|passwort|secret|credential|keychain|token|wallet|recovery.key|login data|cookies")
BROWSERS = ("chrome", "chromium", "safari", "firefox", "brave", "microsoft/edge", "vivaldi", "opera")


def folder_category(folder: Path) -> Category | None:
    path = folder.as_posix().casefold().rstrip("/") + "/"
    if any(part in path for part in ("/.trash/", "/.trashes/", "/$recycle.bin/")):
        return Category.TRASH
    if any(part in path for part in ("/mobilesync/backup/", "/backups.backupdb/", "/windowsimagebackup/", "/filehistory/")):
        return Category.BACKUPS
    if "/users/shared/" in path or "/users/public/" in path:
        return Category.SHARED
    if path.startswith(("/system/", "/private/var/vm/", "/usr/", "/bin/", "/sbin/", "/windows/")) or path[2:].startswith("/windows/"):
        return Category.SYSTEM
    if ".app/" in path or any(p in path for p in ("/applications/", "/program files/", "/program files (x86)/")):
        return Category.APPS
    if "/com.docker.docker/" in path or "/docker/" in path or "/.docker/" in path:
        return Category.DOCKER
    if any(p in path for p in ("/.venv/", "/venv/", "/virtualenvs/", "/.virtualenvs/", "/conda/envs/")):
        return Category.ENV
    if any(p in path for p in ("/huggingface/hub/", "/.ollama/models/", "/.lmstudio/models/", "/models--")):
        return Category.MODELS
    if "/deriveddata/" in path or "/node_modules/" in path or "/.git/" in path:
        return Category.DEVELOPER
    if any(p in path for p in ("/caches/", "/cache/", "/cache2/", "/code cache/", "/gpucache/", "/.cache/", "/.npm/_cacache/")):
        return Category.BROWSER if any(b in path for b in BROWSERS) else Category.CACHES
    if "/logs/" in path or "/var/log/" in path:
        return Category.LOGS
    if any(p in path for p in ("/tmp/", "/temp/", "/var/folders/")):
        return Category.TEMP
    if any(p in path for p in ("/developer/", "/build/", "/target/", "/dist/", "/.gradle/", "/.cargo/")):
        return Category.DEVELOPER
    if "/downloads/" in path:
        return Category.DOWNLOADS
    if ".photoslibrary/" in path:
        return Category.PHOTOS
    if "/library/" in path or "/appdata/" in path or "/programdata/" in path:
        return Category.APP_DATA
    return None


def category(base: Category | None, name: str, suffix: str) -> Category:
    if base is not None and base in (Category.SYSTEM, Category.APPS, Category.DOCKER, Category.BACKUPS,
                Category.SHARED, Category.TRASH, Category.ENV):
        return base
    if suffix in WEIGHTS:
        return Category.MODELS
    if base is not None and base in (Category.CACHES, Category.BROWSER, Category.LOGS, Category.MODELS, Category.DEVELOPER):
        return base
    if suffix == ".log" or ROTATED.search(name):
        return Category.LOGS
    if suffix in (".tmp", ".temp"):
        return Category.TEMP
    if suffix in CATEGORIES["Archives"] or suffix in INSTALLERS:
        return Category.ARCHIVES
    if base is not None:
        return base
    if suffix in CATEGORIES["Images"] or suffix in CATEGORIES["Videos"]:
        return Category.PHOTOS
    if suffix in CATEGORIES["Audio"]:
        return Category.AUDIO
    if suffix in CATEGORIES["Documents"]:
        return Category.DOCUMENTS
    return Category.OTHER


def area(folder: Path, home: Path) -> str:
    if not folder.is_relative_to(home):
        return ""
    rel = folder.relative_to(home)
    path = rel.as_posix().casefold() + "/"
    if not path.startswith(("library/caches/pip/", "library/caches/uv/", "library/caches/homebrew/downloads/",
                            "appdata/local/pip/cache/", "appdata/local/uv/cache/", "library/logs/",
                            "appdata/local/logs/", "downloads/", "documents/", "desktop/")):
        return ""
    if cloud_path(rel) or PRIVATE.search(path) or any(
        part.startswith(".") or part.casefold().endswith((".app", ".bundle", ".framework", ".photoslibrary", ".pkg"))
        or not safe_name(part) for part in rel.parts
    ):
        return ""
    if path.startswith(("library/caches/pip/", "library/caches/uv/", "library/caches/homebrew/downloads/",
                        "appdata/local/pip/cache/", "appdata/local/uv/cache/")):
        return "package"
    if path.startswith(("library/logs/", "appdata/local/logs/")):
        return "logs"
    if path.startswith(("downloads/", "documents/", "desktop/")) and not any(
        word in path for word in ("profile", "browser", "appdata/", "library/", "backup", *BROWSERS)
    ):
        return "personal"
    return ""


def policy(zone: str, kind: Category, name: str, suffix: str, info: os.stat_result,
           days: int, opened: bool) -> tuple[Risk, Reason]:
    if info.st_nlink != 1:
        return Risk.PROTECTED, Reason.LINK
    if opened:
        return Risk.BUSY, Reason.OPEN
    if kind == Category.MODELS:
        return Risk.PROTECTED, Reason.MODEL
    if days >= 90:
        if kind == Category.ENV:
            return Risk.PROTECTED, Reason.ENV
        if kind == Category.DEVELOPER:
            return Risk.PROTECTED, Reason.BUILD
    if zone and kind not in (Category.DEVELOPER, Category.ENV, Category.APPS, Category.APP_DATA) and not (
        name.startswith((".", "~$")) or PRIVATE.search(name) or not safe_name(name)
        or getattr(info, "st_flags", 0) & EXCLUDED_MAC or getattr(info, "st_file_attributes", 0) & EXCLUDED_WIN
        or (os.name != "nt" and info.st_uid != os.getuid())
    ):
        if days >= 30:
            if zone == "package" and kind == Category.CACHES and (suffix in (".whl", ".body", ".gz", ".zip") or re.fullmatch("[a-f0-9]{32,}", name)):
                return Risk.SAFE, Reason.PACKAGE
            if zone == "logs" and kind == Category.LOGS and ROTATED.search(name):
                return Risk.SAFE, Reason.LOG
        if zone == "personal" and suffix in ORDINARY and kind in (
            Category.DOCUMENTS, Category.DOWNLOADS, Category.PHOTOS, Category.AUDIO, Category.ARCHIVES
        ):
            if suffix in INSTALLERS and days >= 90:
                return Risk.REVIEW, Reason.INSTALLER
            if kind == Category.DOWNLOADS and days >= 90 and info.st_size >= 100_000_000:
                return Risk.REVIEW, Reason.DOWNLOAD
            return Risk.REVIEW, Reason.PERSONAL
    if days >= 30:
        if kind == Category.TEMP:
            return Risk.PROTECTED, Reason.TEMP
        if kind in (Category.CACHES, Category.BROWSER):
            return Risk.PROTECTED, Reason.CACHE
    return Risk.PROTECTED, Reason.MANAGED
