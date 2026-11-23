"""Resolve chat preferences without downloading models or allocating weights."""

import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache

from PySide6.QtCore import QSettings

from luma.ai.config import AIConfig
from luma.ai.model_catalog import (
    BALANCED,
    LIGHT,
    PROFILES,
    QUALITY,
    QUALITY_MIN_RAM,
    ModelProfile,
)
from luma.paths import APPLICATION_NAME

PROFILE_KEY = "local_model/profile"
CONTEXT_KEY = "local_model/context_tokens"
CONTEXT_OPTIONS = (1024, 2048, 3072, 4096)


def model_settings() -> QSettings:
    return QSettings(APPLICATION_NAME, APPLICATION_NAME)


@cache
def system_memory_bytes() -> int:
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class MemoryStatus(ctypes.Structure):
            _fields_ = [
                ("length", wintypes.DWORD), ("load", wintypes.DWORD),
                ("total_physical", ctypes.c_uint64), ("available_physical", ctypes.c_uint64),
                ("total_page_file", ctypes.c_uint64), ("available_page_file", ctypes.c_uint64),
                ("total_virtual", ctypes.c_uint64), ("available_virtual", ctypes.c_uint64),
                ("available_extended_virtual", ctypes.c_uint64),
            ]

        status = MemoryStatus()
        status.length = ctypes.sizeof(MemoryStatus)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return int(status.total_physical)
        return 0
    try:
        return os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    except (AttributeError, OSError, ValueError):
        return 0


@dataclass(frozen=True)
class ModelSelection:
    config: AIConfig
    notice: str = ""


def resolve_profile(
    requested: ModelProfile,
    context: int,
    installed: Callable[[ModelProfile], bool],
    memory_bytes: int,
    *,
    first_use: bool,
) -> ModelSelection:
    if requested == QUALITY:
        if memory_bytes >= QUALITY_MIN_RAM and installed(QUALITY):
            return ModelSelection(QUALITY.config(context))
        for fallback in (BALANCED, LIGHT):
            if installed(fallback):
                reason = "Quality recommends at least 12 GiB RAM." if memory_bytes < QUALITY_MIN_RAM else (
                    "Install Quality in Model Setup to use it."
                )
                return ModelSelection(fallback.config(min(context, fallback.default_context)),
                                      f"Using {fallback.name}. {reason}")
        if memory_bytes < QUALITY_MIN_RAM:
            raise FileNotFoundError("Install Light or Balanced in Model Setup for this computer.")
    if first_use and not installed(requested):
        alternatives = (LIGHT, QUALITY) if memory_bytes >= QUALITY_MIN_RAM else (LIGHT,)
        for fallback in alternatives:
            if installed(fallback):
                return ModelSelection(fallback.config(fallback.default_context),
                                      f"Using the installed {fallback.name} profile.")
    return ModelSelection(requested.config(context))


def selected_model() -> ModelSelection:
    if sys.platform == "win32":
        from luma.windows_models import installed_model
    else:
        from luma.models import installed_model

    def installed(profile: ModelProfile) -> bool:
        try:
            installed_model(profile.variant.repo)
        except FileNotFoundError:
            return False
        return True

    settings = model_settings()
    name = settings.value(PROFILE_KEY)
    requested = next((profile for profile in PROFILES if profile.name == name), BALANCED)
    stored_context = str(settings.value(CONTEXT_KEY, requested.default_context))
    context = next((size for size in CONTEXT_OPTIONS if str(size) == stored_context), requested.default_context)
    return resolve_profile(requested, context, installed, system_memory_bytes(), first_use=name is None)
