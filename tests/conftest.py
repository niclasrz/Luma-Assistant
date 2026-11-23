from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from luma import paths


@pytest.fixture(scope="session")
def app() -> QApplication:
    instance = QApplication.instance()
    return instance if isinstance(instance, QApplication) else QApplication([])


@pytest.fixture(autouse=True)
def isolate_application_data(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(paths.QStandardPaths, "writableLocation", lambda kind: str(tmp_path))
