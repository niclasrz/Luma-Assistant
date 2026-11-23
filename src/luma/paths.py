"""Application resources and storage isolated from earlier Luma installations."""

import os
from pathlib import Path

from PySide6.QtCore import QSettings, QStandardPaths

APPLICATION_NAME = "Luma Assistant"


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


def model_cache_directory() -> Path:
    models = data_directory() / "models"
    # Hugging Face's Xet downloader uses its own cache even with cache_dir set.
    os.environ.setdefault("HF_XET_CACHE", str(models / "xet"))
    return models / "huggingface"
