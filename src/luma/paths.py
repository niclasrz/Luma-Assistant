"""Application resources and storage isolated from earlier Luma installations."""

from pathlib import Path

from PySide6.QtCore import QStandardPaths


def resource_path(*parts: str) -> Path:
    return Path(__file__).resolve().parent.joinpath(*parts)


def data_directory() -> Path:
    root = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.GenericDataLocation))
    directory = root / "Luma-Assistant"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def legacy_project() -> None:
    """Do not discover or migrate data from the original Luma project."""
    return None


def database_path() -> Path:
    return data_directory() / "luma.db"
