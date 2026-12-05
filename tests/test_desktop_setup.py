import json
import os
from pathlib import Path
from time import monotonic

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from luma import models
from luma.gui.model_setup import ModelInstaller
from luma.gui.setup import SetupDialog
from luma.gui.window import LumaWindow
from luma.search import catalog


def _wait_for(check, timeout=10):
    deadline = monotonic() + timeout
    while not check() and monotonic() < deadline:
        QTest.qWait(20)
    return check()


def test_setup_requires_save_and_remembers_the_off_choice(app, tmp_path, monkeypatch):
    from luma.gui import setup as setup_module

    db = tmp_path / "db"
    dialog = SetupDialog(db)
    assert not catalog.configured(db) and dialog.mode.currentData() == "recommended"
    dialog.reject()
    assert not catalog.configured(db)
    # Custom folders without a folder used to save an empty index silently; now it asks for a folder.
    notices: list[str] = []
    monkeypatch.setattr(setup_module.QMessageBox, "information", lambda *args: notices.append(args[1]))
    dialog.mode.setCurrentIndex(dialog.mode.findData("custom"))
    dialog.accept()
    assert notices == ["Add a folder"] and not catalog.configured(db)
    dialog.mode.setCurrentIndex(dialog.mode.findData("off"))
    dialog.accept()
    assert catalog.configured(db) and not catalog.needs_setup(db)
    assert catalog.folders(db) == []
    reopened = SetupDialog(db)
    assert reopened.list.count() == 0 and reopened.mode.currentData() == "off"


def test_an_empty_custom_scope_from_an_earlier_version_asks_again(app, tmp_path, monkeypatch):
    monkeypatch.setattr(catalog, "SYSTEM", ())
    db = tmp_path / "db"
    catalog.save_folders(db, [], mode="custom")
    assert catalog.configured(db) and catalog.needs_setup(db)
    assert SetupDialog(db).mode.currentData() == "recommended"
    folder = tmp_path / "Documents"
    folder.mkdir()
    catalog.save_folders(db, [folder], mode="custom")
    assert not catalog.needs_setup(db)


def test_windows_setup_uses_assistant_weather_settings(app, tmp_path, monkeypatch):
    from types import SimpleNamespace

    from PySide6.QtCore import QSettings

    from luma.gui import setup
    from luma.location.windows import WindowsLocationProvider

    preferences = QSettings(str(tmp_path / "preferences.ini"), QSettings.Format.IniFormat)
    calls = []

    def settings():
        calls.append("assistant settings")
        return preferences

    monkeypatch.setattr(setup, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(setup, "application_settings", settings)
    dialog = SetupDialog(tmp_path / "db")
    assert dialog.latitude is not None and dialog.longitude is not None
    dialog.mode.setCurrentIndex(dialog.mode.findData("off"))
    dialog.latitude.setText("47.57")
    dialog.longitude.setText("8.52")
    dialog.accept()

    assert set(calls) == {"assistant settings"}
    location = WindowsLocationProvider(preferences).get_location()
    assert (location.latitude, location.longitude) == (47.57, 8.52)


def test_failed_download_and_retry_release_lock(app, monkeypatch):
    from luma.gui import model_setup
    errors = []
    def failed(*args):
        raise OSError("offline")
    monkeypatch.setattr(model_setup, "install_model", failed)
    for _ in range(2):
        worker = ModelInstaller(models.WHISPER)
        worker.failed.connect(errors.append)
        worker.run()
    assert errors == ["offline", "offline"]
    monkeypatch.setattr(worker, "isInterruptionRequested", lambda: True)
    with pytest.raises(InterruptedError):
        worker.report("progress")


def test_missing_qwen_shard_and_tokenizer(tmp_path):
    (tmp_path / "config.json").write_text('{}')
    (tmp_path / "model.safetensors").write_bytes(b'weights')
    assert not models.model_complete(tmp_path, models.QWEN)
    for name in ('tokenizer.json', 'tokenizer_config.json'):
        (tmp_path / name).write_text('{}')
    assert models.model_complete(tmp_path, models.QWEN)
    (tmp_path / "model.safetensors.index.json").write_text(json.dumps({'weight_map': {'a': 'missing.safetensors'}}))
    assert not models.model_complete(tmp_path, models.QWEN)


def test_index_worker_stops_and_coalesces(app, tmp_path, monkeypatch):
    from luma.gui import index_manager
    monkeypatch.setattr(catalog, 'SYSTEM', ())
    root = tmp_path / 'approved'
    root.mkdir()
    (root / 'file.txt').touch()
    db = tmp_path / 'db'
    catalog.save_folders(db, [root])
    manager = index_manager.IndexManager(db)
    stopped = []
    manager.stopped.connect(lambda: stopped.append(True))
    manager.refresh()
    worker = manager.worker
    manager.refresh()
    assert manager.worker is worker and manager.pending
    manager.shutdown()
    from PySide6.QtCore import QEventLoop
    loop = QEventLoop()
    manager.stopped.connect(loop.quit)
    QTimer.singleShot(5000, loop.quit)
    loop.exec()
    assert stopped and manager.worker is None
    assert not manager.timer.isActive()


def test_window_first_launch_restart_and_shutdown(app, tmp_path, monkeypatch):
    from PySide6.QtCore import QSettings

    from luma.gui import window as module
    from luma.gui.context_menu import LumaContextMenu
    from luma.gui.window_settings import WindowSettings
    from luma.gui.worker_manager import WorkerManager
    db = tmp_path / 'db'
    monkeypatch.setattr(module, 'database_path', lambda: db)
    preferences = QSettings(str(tmp_path / 'preferences.ini'), QSettings.Format.IniFormat)
    monkeypatch.setattr(module, 'WindowSettings', lambda: WindowSettings(preferences))
    monkeypatch.setattr(WorkerManager, 'activate', lambda self: None)
    monkeypatch.setattr(LumaContextMenu, 'refresh_microphones', lambda self: None)
    calls = []
    def setup(self):
        calls.append(True)
        catalog.save_folders(self.db_path, [], mode="off")
        return SetupDialog.DialogCode.Accepted
    monkeypatch.setattr(SetupDialog, 'exec', setup)
    for _ in range(2):
        window = module.LumaWindow()
        window.show()
        assert _wait_for(window.index_manager.timer.isActive)
        window._quit_luma()
        assert _wait_for(lambda current=window: not current.isVisible())
        assert window._shutdown_complete and window._index_stopped
        assert window.index_manager.worker is None
        window.deleteLater()
    assert calls == [True]


def test_notifications_update_approved_temporary_folder(app: QApplication, tmp_path, monkeypatch):
    from luma.gui.index_manager import IndexManager
    from luma.search.matcher import find_file
    monkeypatch.setattr(catalog, 'SYSTEM', ())
    root = tmp_path / 'files'
    root.mkdir()
    db = tmp_path / 'db'
    catalog.save_folders(db, [root])
    manager = IndexManager(db)
    manager.start()
    try:
        assert _wait_for(lambda: bool(manager.watcher.directories()) and not manager.pending and manager.worker is None)
        path = root / 'notified.txt'
        path.touch()
        assert _wait_for(lambda: manager.worker is None and find_file(path.name, db) == path)
    finally:
        manager.shutdown()
        assert _wait_for(lambda: manager.worker is None)


def test_index_reconciles_files_created_before_the_watch_is_installed(app, tmp_path, monkeypatch):
    from luma.gui import index_manager
    from luma.search.matcher import find_file

    monkeypatch.setattr(catalog, "SYSTEM", ())
    root = tmp_path / "files"
    root.mkdir()
    db = tmp_path / "db"
    catalog.save_folders(db, [root])
    path = root / "between-scan-and-watch.txt"
    original_synchronize = index_manager.synchronize

    def create_after_scan(*args):
        errors = original_synchronize(*args)
        if not path.exists():
            path.touch()
        return errors

    monkeypatch.setattr(index_manager, "synchronize", create_after_scan)
    manager = index_manager.IndexManager(db)
    manager.start()
    try:
        assert _wait_for(lambda: manager.worker is None and find_file(path.name, db) == path)
    finally:
        manager.shutdown()
        assert _wait_for(lambda: manager.worker is None)


def test_entire_mac_requires_confirmation_and_remembers_exclusions(app, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from luma.gui import setup

    db = tmp_path / "db"
    root = tmp_path / "Mac"
    root.mkdir()
    excluded = root / "Personal"
    excluded.mkdir()
    real_save = catalog.save_folders
    monkeypatch.setattr(setup, "save_folders",
                        lambda db, selected, **options: real_save(db, selected, entire_root=root, **options))
    dialog = SetupDialog(db)
    dialog.mode.setCurrentIndex(dialog.mode.findData("entire"))
    dialog.add_path(excluded, dialog.exclusions)
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: QMessageBox.StandardButton.Cancel)
    dialog.accept()
    assert not catalog.configured(db)
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: QMessageBox.StandardButton.Yes)
    dialog.accept()
    assert catalog.index_options(db) == ("entire", [excluded])
    reopened = SetupDialog(db)
    assert reopened.mode.currentData() == "entire"
    assert reopened.exclusions.item(0).text() == str(excluded)


@pytest.fixture
def response_window(app: QApplication, tmp_path, monkeypatch):
    from PySide6.QtCore import QSettings

    from luma.gui import window
    from luma.gui.context_menu import LumaContextMenu
    from luma.gui.window_settings import WindowSettings

    db = tmp_path / "db"
    catalog.save_folders(db, [])
    prefs = QSettings(str(tmp_path / "preferences.ini"), QSettings.Format.IniFormat)
    monkeypatch.setattr(window, "database_path", lambda: db)
    monkeypatch.setattr(window, "WindowSettings", lambda: WindowSettings(prefs))
    monkeypatch.setattr(window.LumaWindow, "_start_services", lambda self: None)
    monkeypatch.setattr(LumaContextMenu, "refresh_microphones", lambda self: None)
    result = window.LumaWindow()
    result.show()
    yield result
    result._quit_luma()
    app.processEvents()
    result.deleteLater()


@pytest.mark.parametrize("duration", [4, 8, 15, 30, 0])
def test_response_duration_persists_and_resets(response_window: LumaWindow, duration: int):
    window = response_window
    assert window.response_seconds == 8
    window._set_response_seconds(duration)
    assert window.window_settings.load().response_seconds == duration
    response = "Long response\n" + "Details. " * 160
    window._on_result_ready(response)
    assert window._command_center is None
    assert window.reply.isVisible() and window.reply.details.isVisible()
    assert window.reply.frameGeometry().top() > window.orb.mapToGlobal(window.orb.rect().bottomLeft()).y()
    assert window.responding_timer.isActive() == bool(duration)
    if duration:
        assert window.responding_timer.interval() == duration * 1000
        window.responding_timer.start(100)
    window._on_result_ready(response + " New result.")
    if duration:
        assert window.responding_timer.interval() == duration * 1000
    else:
        assert not window.responding_timer.isActive()
    window._on_listening_started()
    assert not window.responding_timer.isActive()
    assert not window.reply.isVisible()
    window._on_result_ready(response)
    window.reply.dismissed.emit()
    assert not window.responding_timer.isActive()
    assert not window.status_label.isVisible()


def test_timeout_hides_preview_and_keeps_last_response(response_window: LumaWindow):
    from PySide6.QtCore import QEventLoop

    window = response_window
    window._on_result_ready("Full result\n" + "Details. " * 30)
    assert window._command_center is None and window.reply.isVisible()
    loop = QEventLoop()
    window.responding_timer.timeout.connect(loop.quit)
    window.responding_timer.start(10)
    QTimer.singleShot(1000, loop.quit)
    loop.exec()
    assert not window.status_label.isVisible()
    assert not window.reply.isVisible()
    assert window._command_center is None
    window._show_last_result()
    center = window._command_center
    assert center is not None and center.isVisible()
    assert "Full result" in center.chat.orb_result.toPlainText()


def test_long_unbroken_voice_text_stays_on_screen_and_keeps_full_response(response_window: LumaWindow):
    window = response_window
    screen = window.screen()
    assert screen is not None
    available = screen.availableGeometry()
    window.move(available.right() - window.width(), available.top() + 30)
    response = "Rindfleischetikettierungsüberwachungsaufgabenübertragungsgesetz" * 2
    window._on_result_ready(response)
    assert window.reply.width() <= 382 and available.contains(window.reply.frameGeometry())
    assert window.reply.text.text().endswith("…") and window.reply.details.isVisible()
    window.reply.details.click()
    center = window._command_center
    assert center is not None and center.chat.orb_result.toPlainText() == response


def test_voice_converter_stays_visible_when_the_command_finishes(response_window: LumaWindow):
    window = response_window
    window._on_listening_started()
    window._on_tool_requested("converter")
    center = window._command_center
    assert center is not None and center.isVisible()
    window._on_result_ready("Opened Converter.")
    assert center.is_selected(center.converter)
    window._dismiss_response()
    assert center.isVisible()


def test_index_cancellation_pauses_automatic_scans(app, tmp_path, monkeypatch):
    from threading import Event

    from PySide6.QtCore import QEventLoop

    from luma.gui import index_manager

    db = tmp_path / "db"
    catalog.save_folders(db, [])
    started = Event()
    stopped = Event()
    def synchronize(db_path, cancelled, progress, rebuild):
        started.set()
        while not cancelled():
            stopped.wait(0.01)
        stopped.set()
        return []
    monkeypatch.setattr(index_manager, "synchronize", synchronize)
    manager = index_manager.IndexManager(db)
    manager.refresh()
    worker = manager.worker
    assert worker is not None
    assert started.wait(2)
    loop = QEventLoop()
    worker.finished.connect(loop.quit)
    manager.cancel()
    assert stopped.wait(2)
    QTimer.singleShot(1000, loop.quit)
    loop.exec()
    manager.reconcile()
    assert manager.paused and manager.worker is None
    manager.shutdown()


def test_picker_recovers_alternatives_and_accepts_scoped_follow_up(response_window: LumaWindow, tmp_path):
    from datetime import datetime

    from PySide6.QtCore import QDate

    from luma.search.matcher import FileMatch, FileSearch

    window = response_window
    opened = FileMatch(tmp_path / "Laser.pdf", datetime(2026, 11, 10), 100, True)
    newer = FileMatch(tmp_path / "Folder" / "Laser.pdf", datetime(2026, 11, 11), 100, True)
    older = FileMatch(tmp_path / "Archive" / "Laser.pdf", datetime(2026, 11, 9), 100, True)
    window._remember_file_search(FileSearch((opened, newer, older), opened), opened.path)
    window._on_result_ready(f"Opened file: {opened.path}")
    assert window.reply.details.isVisible()
    window.reply.details.click()
    center = window._command_center
    assert center is not None and center.chat.recover_button.isVisible()
    center.chat.recover_button.click()
    picker = window._file_dialog
    assert picker is not None
    assert picker.visible_matches == [newer, older]
    window._on_file_selection_voice(object(), "cancel")
    assert window._file_dialog is picker
    window._on_file_selection_voice(window._file_context, "Show older files")
    assert picker.visible_matches == [older, newer]
    picker.filter.setChecked(True)
    picker.start_date.setDate(QDate(2026, 11, 11))
    picker.end_date.setDate(QDate(2026, 11, 11))
    assert picker.visible_matches == [newer]
    item = picker.files.topLevelItem(0)
    assert item is not None
    assert item.text(1) == str(newer.path.parent)
    window._on_file_selection_voice(window._file_context, "cancel")
    assert window._file_dialog is None


def test_picker_can_select_an_ordinal_and_uses_native_birth_date_when_present(app, tmp_path):
    from datetime import datetime

    from luma.gui.file_selection import FileSelectionDialog
    from luma.search.matcher import FileMatch, FileSearch

    first = FileMatch(tmp_path / "A.pdf", datetime(2026, 11, 10), 100, True, datetime(2026, 1, 1))
    second = FileMatch(tmp_path / "B.pdf", datetime(2026, 11, 11), 100, True)
    dialog = FileSelectionDialog(FileSearch((first, second)))
    dialog.date_kind.setCurrentIndex(1)
    assert dialog.files.headerItem().text(3) == "Date created"
    item = dialog.files.topLevelItem(1)
    assert item is not None
    assert item.text(3) == "—"
    dialog.handle_voice("The second file.")
    assert dialog.selected == second


def test_wake_handoff_waits_for_stream_owner_and_shutdown(app, monkeypatch):
    from PySide6.QtCore import QObject, Signal

    from luma.gui import worker_manager

    class Wake(QObject):
        wake_word_detected = Signal()
        audio_ready = Signal(object)
        command_timed_out = Signal()
        stalled = Signal()
        error_occurred = Signal(str)
        finished = Signal()

        def __init__(self, **kwargs):
            super().__init__()
            self.running = False
            wakes.append(self)

        def start(self):
            self.running = True

        def requestInterruption(self):
            self.running = False

    class Voice(QObject):
        files_ready = Signal(object)
        file_opened = Signal(object, object)
        tool_requested = Signal(str)
        selection_ready = Signal(object, str)
        processing_started = Signal()
        transcript_ready = Signal(str)
        progress = Signal(str, int)
        result_ready = Signal(str)
        error_occurred = Signal(str)
        finished = Signal()

        def __init__(self, microphone_name, selection_context, audio, push_to_talk=False, language=None):
            super().__init__()
            self.audio = audio
            self.selection_context: object | None = selection_context
            self.interrupted = False
            voices.append(self)

        def start(self):
            assert manager.wake_word_worker is None

        def requestInterruption(self):
            self.interrupted = True

    wakes: list[Wake] = []
    voices: list[Voice] = []
    monkeypatch.setattr(worker_manager, "WakeWordWorker", Wake)
    monkeypatch.setattr(worker_manager, "VoiceWorker", Voice)
    manager = worker_manager.WorkerManager(wake_word_enabled=True)
    manager.activate()
    wake, = wakes
    assert manager.wake_word_worker is wake
    # Qt owns the workers, so only deleteLater on this thread destroys them.
    assert wake.parent() is manager
    audio = object()
    wake.wake_word_detected.emit()
    wake.audio_ready.emit(audio)
    assert manager.voice_worker is None and wake.running
    assert not voices
    wake.running = False
    wake.finished.emit()
    voice, = voices
    assert voice.audio is audio and voice.parent() is manager
    stopped = []
    manager.shutdown_finished.connect(lambda: stopped.append(True))
    manager.request_shutdown()
    assert voice.interrupted and not stopped
    voice.finished.emit()
    assert stopped == [True]
    assert manager.voice_worker is None and manager.wake_word_worker is None


@pytest.mark.parametrize("wake_enabled", [False, True])
@pytest.mark.parametrize("outcome", ["allow", "deny", "quit"])
def test_microphone_permission_precedes_capture(app, monkeypatch, wake_enabled, outcome):
    from luma.gui import worker_manager

    pending = []
    started = []
    errors = []
    stopped = []
    decision = None

    def permission(completed):
        if decision is None:
            pending.append(completed)
        return decision

    def start(worker):
        started.append(worker)

    monkeypatch.setattr(worker_manager, "microphone_permission", permission)
    monkeypatch.setattr(worker_manager.VoiceWorker, "start", start)
    monkeypatch.setattr(worker_manager.WakeWordWorker, "start", start)
    manager = worker_manager.WorkerManager(wake_word_enabled=wake_enabled)
    manager.voice_error.connect(errors.append)
    manager.wake_word_error.connect(errors.append)
    manager.shutdown_finished.connect(lambda: stopped.append(True))
    activate = manager.activate if wake_enabled else manager.start_voice
    activate()
    activate()

    complete, = pending
    assert not started and not errors
    if outcome == "quit":
        manager.request_shutdown()
        assert stopped == [True]

    decision = outcome != "deny"
    complete(decision)
    app.processEvents()

    if outcome == "allow":
        worker = manager.wake_word_worker if wake_enabled else manager.voice_worker
        assert worker is not None and started == [worker]
        assert not errors
    elif outcome == "deny":
        assert not started and len(errors) == 1
        assert "System Settings" in errors[0]
    else:
        assert not started and not errors


def test_logo_loads_as_qt_asset_and_icns_is_used_by_bundle(app):
    from PySide6.QtGui import QIcon, QImage

    from luma.paths import resource_path

    png = resource_path("assets", "luma_icon.png")
    image = QImage(str(png))
    assert (image.width(), image.height()) == (1024, 1024)
    assert not QIcon(str(png)).isNull()
    icns = png.with_suffix(".icns")
    assert icns.read_bytes()[:4] == b"icns"
    root = Path(__file__).parents[1]
    spec = (root / "scripts/release/Luma.spec").read_text()
    assert 'icon=str(root / "src/luma/assets/luma_icon.icns")' in spec
    assert '"src/luma/assets/luma_icon.png"' in spec


def test_release_during_permission_prompt_does_not_start_a_deferred_recording(app, monkeypatch):
    from luma.gui import worker_manager

    callbacks = []
    starts = []
    monkeypatch.setattr(worker_manager, "microphone_permission", callbacks.append)
    monkeypatch.setattr(worker_manager.VoiceWorker, "start", starts.append)
    manager = worker_manager.WorkerManager()
    manager.start_voice(push_to_talk=True)
    manager.release_voice()
    callbacks[0](True)
    app.processEvents()
    assert not starts
    assert manager.voice_worker is None


def test_cancelled_worker_cannot_display_a_queued_result(app, monkeypatch):
    from luma.gui import worker_manager

    monkeypatch.setattr(worker_manager, "microphone_permission", lambda callback: True)
    monkeypatch.setattr(worker_manager.VoiceWorker, "start", lambda worker: None)
    manager = worker_manager.WorkerManager()
    results = []
    tools = []
    cancellations = []
    manager.result_ready.connect(results.append)
    manager.tool_requested.connect(tools.append)
    manager.voice_cancelled.connect(lambda: cancellations.append(True))
    manager.start_voice(push_to_talk=True)
    worker = manager.voice_worker
    assert worker is not None
    manager.cancel_voice()
    worker.tool_requested.emit("converter")
    worker.result_ready.emit("Old response")
    assert cancellations == [True]
    assert not results
    assert not tools


def test_picker_open_rechecks_approval_when_a_folder_is_removed(app, tmp_path, monkeypatch):
    from luma.actions import files
    from luma.gui.voice_worker import FileOpenWorker

    monkeypatch.setattr(catalog, "SYSTEM", ())
    root = tmp_path / "approved"
    root.mkdir()
    file = root / "Laser.pdf"
    file.touch()
    db = tmp_path / "index.db"
    catalog.save_folders(db, [root])
    catalog.synchronize(db)
    catalog.save_folders(db, [])

    def unexpected(path):
        raise AssertionError("Removed index entries cannot be opened from a stale picker")

    monkeypatch.setattr(files, "open_file_error", unexpected)
    worker = FileOpenWorker(file, db_path=db)
    results = []
    worker.result_ready.connect(results.append)
    worker.run()
    assert results == [f"File is no longer available in the approved index: {file}"]
