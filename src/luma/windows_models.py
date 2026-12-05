"""Windows model setup. Normal inference never downloads model files."""

import hashlib
from collections.abc import Callable
from pathlib import Path

from luma.ai.model_catalog import BALANCED, PROFILES
from luma.models import WAKE_NAME
from luma.models import install_model as install_wake
from luma.paths import model_cache_directory

WHISPER = "Systran/faster-whisper-small"
_WHISPER_REVISION = "536b0662742c02347bc0e980a01041f333bce120"
_WHISPER_SHA256 = "3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671"
QWEN = BALANCED.windows.repo
_CHAT_MODELS = {profile.windows.repo: profile.windows for profile in PROFILES}
_WHISPER_FILES = ("config.json", "model.bin", "tokenizer.json", "vocabulary.txt")


def installed_model(name: str) -> Path:
    from huggingface_hub import hf_hub_download, snapshot_download

    cache = model_cache_directory(chat=name in _CHAT_MODELS)
    try:
        if name == WHISPER:
            folder = Path(snapshot_download(
                WHISPER,
                revision=_WHISPER_REVISION,
                cache_dir=cache,
                local_files_only=True,
                allow_patterns=list(_WHISPER_FILES),
                token=False,
            ))
            if all((folder / part).is_file() and (folder / part).stat().st_size > 0
                   for part in _WHISPER_FILES) and (folder / "model.bin").stat().st_size == 483_546_902:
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
        folder = Path(snapshot_download(
            WHISPER, revision=_WHISPER_REVISION, cache_dir=cache,
            allow_patterns=list(_WHISPER_FILES), token=False,
        ))
        progress("Verifying downloaded speech model…")
        with (folder / "model.bin").open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != _WHISPER_SHA256:
                raise ValueError("Speech model checksum verification failed.")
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
