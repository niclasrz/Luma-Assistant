"""Windows model setup. Normal inference never downloads model files."""

from pathlib import Path

from huggingface_hub import hf_hub_download, snapshot_download

from luma.models import WAKE_NAME, install_model as install_wake, wake_directory
from luma.paths import data_directory

WHISPER = "Systran/faster-whisper-small"
QWEN = "Qwen/Qwen2.5-3B-Instruct-GGUF"
GGUF_FILE = "qwen2.5-3b-instruct-q4_k_m.gguf"
_WHISPER_FILES = ("config.json", "model.bin", "tokenizer.json")


def installed_model(name: str) -> Path:
    cache = data_directory() / "models" / "huggingface"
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
        elif name == QWEN:
            file = Path(hf_hub_download(
                QWEN, GGUF_FILE, cache_dir=cache, local_files_only=True,
            ))
            if file.is_file() and file.stat().st_size > 100_000_000:
                return file
        else:
            raise ValueError(f"Unsupported model: {name}")
    except Exception:
        # Hugging Face uses several distinct exceptions for an absent offline cache.
        pass
    raise FileNotFoundError(f"{name} is missing. Use Luma > Model Setup to install it.")


def install_model(name: str, progress) -> None:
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
    cache = data_directory() / "models" / "huggingface"
    progress(f"Downloading {name}. The initial download requires internet access.")
    if name == WHISPER:
        snapshot_download(
            WHISPER, cache_dir=cache,
            allow_patterns=["config.json", "model.bin", "tokenizer.json", "vocabulary.txt"],
        )
    elif name == QWEN:
        hf_hub_download(QWEN, GGUF_FILE, cache_dir=cache)
    else:
        raise ValueError(f"Unsupported model: {name}")
    installed_model(name)
    progress("Model installation complete.")
