"""Application resources and storage isolated from earlier Luma installations."""

import os
from pathlib import Path

from PySide6.QtCore import QSettings, QStandardPaths

APPLICATION_NAME = "Luma Assistant"
CHAT_STORAGE_KEY = "local_model/storage_parent"


def application_settings() -> QSettings:
    return QSettings(
        QSettings.defaultFormat(), QSettings.Scope.UserScope, APPLICATION_NAME, APPLICATION_NAME,
    )


def resource_path(*parts: str) -> Path:
    return Path(__file__).resolve().parent.joinpath(*parts)


def data_directory() -> Path:
    root = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.GenericDataLocation))
    directory = root / "Luma-Assistant"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def database_path() -> Path:
    return data_directory() / "luma.db"


def model_cache_directory(*, chat: bool = False) -> Path:
    models = data_directory() / "models"
    # Hugging Face's Xet downloader uses its own cache even with cache_dir set.
    os.environ.setdefault("HF_XET_CACHE", str(models / "xet"))
    if chat:
        parent = application_settings().value(CHAT_STORAGE_KEY)
        if isinstance(parent, str) and parent:
            return Path(parent) / "Luma-Assistant-Models" / "huggingface"
    return models / "huggingface"


def set_chat_storage_parent(parent: Path | None) -> None:
    settings = application_settings()
    if parent is None:
        settings.remove(CHAT_STORAGE_KEY)
    else:
        parent = parent.resolve(strict=True)
        directory = parent / "Luma-Assistant-Models" / "huggingface"
        if not parent.is_dir() or directory.resolve() != directory:
            raise ValueError("Choose a regular directory for Luma's model cache.")
        directory.mkdir(parents=True, exist_ok=True)
        settings.setValue(CHAT_STORAGE_KEY, str(parent))
    settings.sync()
    if settings.status() != QSettings.Status.NoError:
        raise OSError("Could not save the model storage setting.")
