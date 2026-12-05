from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QSettings
from PySide6.QtWidgets import QApplication

from luma import paths


@pytest.fixture(scope="session")
def app() -> Iterator[QApplication]:
    instance = QApplication.instance()
    if isinstance(instance, QApplication):
        yield instance
        return
    owned = QApplication([])
    try:
        yield owned
    finally:
        # Finish destroying Qt objects while the interpreter and PySide bindings are active.
        owned.closeAllWindows()
        owned.processEvents()
        owned.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        owned.shutdown()


@pytest.fixture(autouse=True)
def isolate_application_data(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    monkeypatch.setattr(paths.QStandardPaths, "writableLocation", lambda kind: str(tmp_path))
    previous = QSettings.defaultFormat()
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(tmp_path / "settings"))
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.SystemScope, str(tmp_path / "system"))
    # Weather and calendar follow-ups and the cached location fix are process memory; keep tests independent.
    from luma.agenda import request as agenda
    from luma.weather import locate

    locate.forget()
    agenda.forget()
    try:
        yield
    finally:
        locate.forget()
        agenda.forget()
        QSettings.setDefaultFormat(previous)
