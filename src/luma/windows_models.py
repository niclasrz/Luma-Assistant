"""Windows model setup. Normal inference never downloads model files."""

import hashlib
from collections.abc import Callable
from pathlib import Path

from luma.ai.model_catalog import BALANCED, PROFILES
from luma.models import WAKE_NAME
from luma.models import install_model as install_wake
from luma.paths import model_cache_directory

WHISPER = "Systran/faster-whisper-small"
QWEN = BALANCED.windows.repo
_CHAT_MODELS = {profile.windows.repo: profile.windows for profile in PROFILES}
_WHISPER_FILES = ("config.json", "model.bin", "tokenizer.json")


def installed_model(name: str) -> Path:
    from huggingface_hub import hf_hub_download, snapshot_download

    cache = model_cache_directory(chat=name in _CHAT_MODELS)
    try:
        if name == WHISPER:
            folder = Path(snapshot_download(
                WHISPER,
                cache_dir=cache,
                local_files_only=True,
                allow_patterns=["config.json", "model.bin", "tokenizer.json", "vocabulary.txt"],
            ))
            if all((folder / part).is_file() and (folder / part).stat().st_size > 0
                   for part in _WHISPER_FILES):
                return folder
        elif name in _CHAT_MODELS:
            model = _CHAT_MODELS[name]
            file = Path(hf_hub_download(
                name, model.file, revision=model.revision, cache_dir=cache, local_files_only=True, token=False,
            ))
            if file.is_file() and file.stat().st_size == model.size:
                return file
    except (OSError, ValueError):
        pass
    raise FileNotFoundError(f"{name} is missing. Use Luma > Model Setup to install it.")


def install_model(name: str, progress: Callable[[str], None]) -> None:
    if name == WAKE_NAME:
        install_wake(name, progress)
        return
    try:
        installed_model(name)
    except FileNotFoundError:
        pass
    else:
        progress("Model already installed.")
        return
    from huggingface_hub import hf_hub_download, snapshot_download

    cache = model_cache_directory(chat=name in _CHAT_MODELS)
    progress(f"Downloading {name}. The initial download requires internet access.")
    if name == WHISPER:
        snapshot_download(
            WHISPER, cache_dir=cache,
            allow_patterns=["config.json", "model.bin", "tokenizer.json", "vocabulary.txt"],
        )
    elif name in _CHAT_MODELS:
        model = _CHAT_MODELS[name]
        file = Path(hf_hub_download(name, model.file, revision=model.revision, cache_dir=cache, token=False))
        progress("Verifying downloaded model…")
        with file.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != model.sha256:
                raise ValueError("Chat model checksum verification failed.")
    else:
        raise ValueError(f"Unsupported model: {name}")
    installed_model(name)
    progress("Model installation complete.")
