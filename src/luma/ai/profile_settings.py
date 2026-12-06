"""Resolve chat preferences without downloading models or allocating weights."""

import sys
from collections.abc import Callable
from dataclasses import dataclass

from luma.ai.config import AIConfig
from luma.ai.custom_models import active
from luma.ai.model_catalog import (
    BALANCED,
    PROFILES,
    ModelProfile,
)
from luma.paths import application_settings

PROFILE_KEY = "local_model/profile"
CONTEXT_KEY = "local_model/context_tokens"
CONTEXT_OPTIONS = (1024, 2048, 3072, 4096)


@dataclass(frozen=True)
class ModelSelection:
    config: AIConfig
    notice: str = ""


def resolve_profile(
    requested: ModelProfile,
    context: int,
    installed: Callable[[ModelProfile], bool],
    *,
    first_use: bool,
) -> ModelSelection:
    if first_use and not installed(requested):
        for fallback in PROFILES:
            if fallback != requested and installed(fallback):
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

    settings = application_settings()
    name = settings.value(PROFILE_KEY)
    saved = next((profile for profile in PROFILES if profile.name == name), None)
    requested = saved or BALANCED
    stored_context = str(settings.value(CONTEXT_KEY, requested.default_context))
    context = next((size for size in CONTEXT_OPTIONS if str(size) == stored_context), requested.default_context)
    builtin = resolve_profile(requested, context, installed, first_use=saved is None)
    custom = active(settings)
    if custom is not None:
        from pathlib import Path

        if Path(custom.path).exists():
            return ModelSelection(custom.config)
        return ModelSelection(builtin.config, "The custom model is unavailable. Using the previous built-in profile.")
    return builtin
