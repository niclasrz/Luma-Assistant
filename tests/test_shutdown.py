"""Bounded application shutdown, wake-listener recovery and retired preferences."""

import logging
import os
from threading import Event
from time import monotonic
from typing import ClassVar
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QObject, QSettings, QThread, Signal
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMessageBox

from luma.audio.microphone import MicrophoneStalled
from luma.gui import wake_word_worker, worker_manager
from luma.gui import window as module
from luma.gui.context_menu import LumaContextMenu
from luma.gui.model_setup import ModelSetupDialog
from luma.gui.window_settings import RETIRED_KEYS, WindowSettings
from luma.search import catalog


def _wait_for(check, timeout=5.0):
    deadline = monotonic() + timeout
    while not check() and monotonic() < deadline:
        QTest.qWait(20)
    return check()


class Blocked(QThread):
    """A worker stuck in a call that never observes interruption."""

    def __init__(self, parent: QObject, release: Event) -> None:
        super().__init__(parent)
        self.release = release

    def run(self) -> None:
        self.release.wait(30)


@pytest.fixture
def make_window(app, tmp_path, monkeypatch):
    db = tmp_path / "db"
    catalog.save_folders(db, [])
    preferences = QSettings(str(tmp_path / "preferences.ini"), QSettings.Format.IniFormat)
    monkeypatch.setattr(module, "database_path", lambda: db)
    monkeypatch.setattr(module, "WindowSettings", lambda: WindowSettings(preferences))
    monkeypatch.setattr(module.LumaWindow, "_start_services", lambda self: None)
    monkeypatch.setattr(LumaContextMenu, "refresh_microphones", lambda self: None)
    created: list[module.LumaWindow] = []
    releases: list[Event] = []

    def create(**options) -> module.LumaWindow:
        window = module.LumaWindow(**options)
        window.show()
        created.append(window)
        return window

    create.releases = releases  # type: ignore[attr-defined]
    yield create
    for release in releases:
        release.set()
    for window in created:
        for thread in window.findChildren(QThread):
            thread.wait(2000)
        window._finish_shutdown_if_ready()
        window._shutdown_deadline.stop()
        window.deleteLater()
    app.processEvents()


def _blocked_worker(make_window, window) -> tuple[Blocked, Event]:
    release = Event()
    make_window.releases.append(release)
    worker = Blocked(window, release)
    worker.start()
    return worker, release


def test_idle_application_quits_without_the_fallback(make_window):
    exits = []
    window = make_window(exit_process=exits.append)
    window._quit_luma()
    assert _wait_for(lambda: not window.isVisible(), 2)
    assert exits == []
    assert not window._shutdown_deadline.isActive() and not window._shutdown_poll.isActive()


def test_quit_waits_for_a_worker_that_finishes_in_time(make_window):
    exits = []
    window = make_window(exit_process=exits.append)
    _worker, release = _blocked_worker(make_window, window)
    window._quit_luma()
    QTest.qWait(200)
    assert window.isVisible() and "Blocked" in window.shutdown_pending()
    release.set()
    assert _wait_for(lambda: not window.isVisible(), 3)
    assert exits == []


def test_unresponsive_worker_cannot_keep_the_application_open(make_window, monkeypatch, caplog):
    monkeypatch.setattr(module, "SHUTDOWN_GRACE_MS", 300)
    exits = []
    window = make_window(exit_process=exits.append)
    _blocked_worker(make_window, window)
    started = monotonic()
    with caplog.at_level(logging.WARNING, logger=module.__name__):
        window._quit_luma()
        assert _wait_for(lambda: exits == [0], 3)
    assert monotonic() - started < 2
    pending = caplog.messages[-1].partition("still stopping: ")[2].split(", ")
    assert "Blocked" in pending
    # A running QThread is never destroyed by an orderly close, which would abort the process.
    assert window.isVisible()


def test_shutdown_never_exits_the_process_without_an_explicit_fallback(make_window, monkeypatch):
    monkeypatch.setattr(module, "SHUTDOWN_GRACE_MS", 100)
    window = make_window()
    _blocked_worker(make_window, window)
    window._quit_luma()
    assert _wait_for(lambda: not window._shutdown_deadline.isActive(), 2)
    assert window.isVisible()


def test_closing_the_panel_does_not_quit_the_application(make_window):
    window = make_window()
    window._show_command_center()
    center = window._command_center
    assert center is not None and center.isVisible()
    center.close()
    QTest.qWait(50)
    assert window.isVisible() and not window._closing
    window._show_command_center()
    assert center.isVisible()


def test_quitting_hides_the_panel_and_refuses_new_work(make_window):
    window = make_window()
    window._show_command_center()
    center = window._command_center
    assert center is not None
    _worker, release = _blocked_worker(make_window, window)
    window._quit_luma()
    assert not center.isVisible() and not window.reply.isVisible()
    window._start_voice()
    window._show_command_center()
    window._set_panel_shortcut("L")
    assert window.manager.voice_worker is None and not window.manager._pending_voice_start
    assert not center.isVisible() and window._panel_shortcut is None
    release.set()
    assert _wait_for(lambda: not window.isVisible(), 3)


@pytest.mark.parametrize("answer", [QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes])
def test_quitting_during_a_model_download_asks_and_cancels_it(make_window, monkeypatch, answer):
    window = make_window()
    dialog = ModelSetupDialog(window)
    installer = Mock()
    dialog.worker = installer
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *args, **kwargs: asked.append(args[1]) or answer)
    window._quit_luma()
    assert asked == ["Model installation"]
    if answer == QMessageBox.StandardButton.No:
        assert not window._closing and window.isVisible()
        installer.requestInterruption.assert_not_called()
    else:
        assert window._closing
        installer.requestInterruption.assert_called_once()
    dialog.worker = None
    dialog.deleteLater()


def test_stalled_wake_listener_reports_a_stall_instead_of_an_error(monkeypatch):
    def stalled(**_kwargs):
        raise MicrophoneStalled("no audio")

    monkeypatch.setattr(wake_word_worker, "listen_for_wake_word", stalled)
    worker = wake_word_worker.WakeWordWorker()
    events = []
    worker.stalled.connect(lambda: events.append("stalled"))
    worker.error_occurred.connect(lambda message: events.append(message))
    worker.run()
    assert events == ["stalled"]


class FakeWake(QObject):
    wake_word_detected = Signal()
    audio_ready = Signal(object)
    command_timed_out = Signal()
    stalled = Signal()
    error_occurred = Signal(str)
    finished = Signal()
    created: ClassVar[list["FakeWake"]] = []

    def __init__(self, **_kwargs) -> None:
        super().__init__()
        self.interrupted = False
        FakeWake.created.append(self)

    def start(self) -> None:
        pass

    def requestInterruption(self) -> None:
        self.interrupted = True


def test_stalled_microphone_restarts_wake_listening_with_backoff(app, monkeypatch):
    FakeWake.created = []
    monkeypatch.setattr(worker_manager, "WakeWordWorker", FakeWake)
    monkeypatch.setattr(worker_manager, "WAKE_RESTART_MS", (30, 60))
    manager = worker_manager.WorkerManager(wake_word_enabled=True)
    errors = []
    ended = []
    manager.wake_word_error.connect(errors.append)
    manager.wake_capture_ended.connect(lambda: ended.append(True))
    manager.activate()
    for attempt, interval in enumerate((30, 60, 60), start=1):
        wake = FakeWake.created[-1]
        wake.stalled.emit()
        wake.finished.emit()
        assert manager.wake_word_worker is None and manager._wake_restart.interval() == interval
        assert _wait_for(lambda count=attempt: len(FakeWake.created) == count + 1, 2)
    assert errors == []
    assert ended == []
    wake = FakeWake.created[-1]
    wake.wake_word_detected.emit()
    assert manager._wake_stalls == 0
    wake.command_timed_out.emit()
    assert ended == []
    wake.finished.emit()
    assert ended == [True]


def test_shutdown_cancels_a_pending_wake_restart(app, monkeypatch):
    FakeWake.created = []
    monkeypatch.setattr(worker_manager, "WakeWordWorker", FakeWake)
    manager = worker_manager.WorkerManager(wake_word_enabled=True)
    stopped = []
    manager.shutdown_finished.connect(lambda: stopped.append(True))
    manager.activate()
    wake = FakeWake.created[-1]
    wake.stalled.emit()
    wake.finished.emit()
    assert manager._wake_restart.isActive()
    manager.request_shutdown()
    assert not manager._wake_restart.isActive() and stopped == [True]
    QTest.qWait(50)
    assert len(FakeWake.created) == 1


def test_retired_cloud_preferences_are_removed_and_others_kept(app, tmp_path):
    settings = QSettings(str(tmp_path / "legacy.ini"), QSettings.Format.IniFormat)
    for key in RETIRED_KEYS:
        settings.setValue(key, "OPENAI" if key == "screen/cloud_provider" else "legacy-model")
    settings.setValue("always_on_top", True)
    settings.setValue("integrations/google_calendar/connected", True)
    preferences = WindowSettings(settings).load()
    assert preferences.always_on_top
    remaining = set(settings.allKeys())
    assert not remaining & set(RETIRED_KEYS)
    assert "integrations/google_calendar/connected" in remaining


def test_application_starts_with_legacy_provider_preferences(make_window, tmp_path):
    from luma.paths import application_settings

    shared = application_settings()
    shared.setValue("screen/cloud_provider", "ANTHROPIC")
    shared.setValue("integrations/cloud-openai/model", "legacy-model")
    window = make_window()
    window._show_command_center()
    center = window._command_center
    assert center is not None
    pages = [center.settings_group.navigation.itemText(index) for index in range(center.settings_group.navigation.count())]
    assert "Integrations" not in pages
    assert not hasattr(center.chat, "reply_source")


def test_quit_during_an_online_lookup_stops_the_request(make_window, monkeypatch):
    from luma.web import search
    from luma.web.providers import Hit

    started = Event()
    cancelled = Event()

    class Stalled:
        name = "GDELT"

        def search(self, query: str, stop) -> list[Hit]:
            started.set()
            while not stop():
                Event().wait(0.02)
            cancelled.set()
            raise InterruptedError("Online lookup cancelled.")

    monkeypatch.setattr(search, "providers_for", lambda plan, general: [Stalled()])
    exits = []
    window = make_window(exit_process=exits.append)
    window._show_command_center()
    center = window._command_center
    assert center is not None
    center.chat.online_lookup.setChecked(True)
    center.chat.question.setText("Search the web for the latest Rust release news")
    center.chat.send_button.click()
    assert _wait_for(started.is_set, 3) and center.chat.busy
    begun = monotonic()
    window._quit_luma()
    assert _wait_for(lambda: not window.isVisible(), 4)
    assert cancelled.wait(1)
    assert monotonic() - begun < 2 and exits == []
