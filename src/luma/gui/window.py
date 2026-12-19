"""The Luma window: widgets, menus, and status presentation."""

from __future__ import annotations

import logging
import os
import re
import sqlite3
import sys
from collections.abc import Callable
from dataclasses import replace
from importlib import import_module
from pathlib import Path
from threading import Event
from time import monotonic, time
from typing import TYPE_CHECKING, cast, get_args

from PySide6.QtCore import QPoint, QProcess, Qt, QThread, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QCloseEvent,
    QDesktopServices,
    QFont,
    QIcon,
    QKeySequence,
    QMoveEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QLabel,
    QMainWindow,
    QMenuBar,
    QMessageBox,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from luma.agenda import answer as agenda_answer
from luma.core.clarification import CANCEL, clarifications, normalize
from luma.core.presentation import ResultCard
from luma.gui.automations import AutomationManager
from luma.gui.chat_panel import LocalChatWorker
from luma.gui.context_menu import LumaContextMenu
from luma.gui.display_options import system_display_options
from luma.gui.feedback import Cue, InteractionFeedback
from luma.gui.file_selection import FileSelectionDialog
from luma.gui.index_manager import IndexManager
from luma.gui.model_setup import ModelSetupDialog
from luma.gui.now_playing import CONTROLS, TASKS, NowPlaying
from luma.gui.now_playing import enabled as preference_enabled
from luma.gui.orb import OrbState, OrbWidget
from luma.gui.orb_reply import OrbReply, display_number, is_dark, style_floating_text
from luma.gui.response_view import ResponseDialog
from luma.gui.setup import SetupDialog
from luma.gui.status_pill import (
    PILL_PUBLIC_RESULTS,
    Source,
    Status,
    StatusPill,
    activity_text,
    island_enabled,
)
from luma.gui.typography import install_typography
from luma.gui.update_settings import Updates
from luma.gui.voice_worker import FileOpenWorker
from luma.gui.window_settings import RESPONSE_DURATIONS, WindowSettings
from luma.gui.worker_manager import WorkerManager
from luma.knowledge import Citation
from luma.paths import (
    APPLICATION_NAME,
    application_settings,
    database_path,
    resource_path,
)
from luma.playback import NEXT, PAUSE, PLAY, PREVIOUS, Playback
from luma.search.catalog import needs_setup
from luma.search.matcher import FileSearch
from luma.selection import SHORTCUT_KEY
from luma.selection.shortcut import PANEL_SHORTCUT
from luma.version import RELEASE_VERSION

if TYPE_CHECKING:
    from luma.agenda.sources import Saved
    from luma.diagnostics import Request as PowerRequest
    from luma.diagnostics.power import KeepAwake
    from luma.gui.agenda_writer import AgendaWriter
    from luma.gui.agenda_writer import Proposal as EventProposal
    from luma.gui.command_center import CommandCenter
    from luma.gui.desktop_job import DesktopJob
    from luma.gui.desktop_organizer import DesktopOrganizer
    from luma.gui.selected_text import CaptureWorker, SelectionWorker
    from luma.maintenance.journal import Outcome
    from luma.maintenance.organize import Proposal
    from luma.maintenance.plans import Plan
    from luma.selection import Capture
    from luma.selection.shortcut import Shortcut
    from luma.window_management import WindowManager

WINDOW_WIDTH = 240
WINDOW_HEIGHT = 125
# Cooperative shutdown normally completes within a second. Native calls such as
# OCR, audio-device start-up or a scan of a stalled volume cannot be interrupted,
# so quitting never waits longer than this.
SHUTDOWN_GRACE_MS = 6000
# Operation stages reported by workers and panels, shown in the status island.
_ACTIVE_STAGES = {
    "searching": Status.SEARCHING_WEB, "reading": Status.READING_SOURCES, "loading": Status.LOADING_MODEL,
    "generating": Status.GENERATING, "weather": Status.WEATHER, "ocr": Status.OCR, "selected-text": Status.SELECTED_TEXT,
    "searching-files": Status.SEARCHING_FILES, "calendar": Status.CALENDAR,
    "quote": Status.MARKET_QUOTE, "indexing": Status.SEARCHING_FILES,
    "processing": Status.THINKING,
}
_FINAL_STAGES = {
    "done": Status.DONE, "error": Status.ERROR, "offline": Status.OFFLINE, "cancelled": Status.CANCELLED,
    "files-found": Status.FILES_FOUND, "events": Status.EVENTS, "next-event": Status.NEXT_EVENT,
}


def exit_process(code: int = 0) -> None:
    """End the process without destroying threads that are still inside native calls."""
    # Graceful quit uses normal interpreter cleanup. At the deadline another
    # thread may hold a logging or stream lock, so do not wait for either.
    os._exit(code)


class LumaWindow(QMainWindow):
    """GUI shell; WorkerManager owns the microphone and worker lifecycle."""

    selection_invoked = Signal()
    keep_awake_changed = Signal(object, str)
    panel_invoked = Signal()

    def __init__(self, *, exit_process: Callable[[int], None] | None = None) -> None:
        super().__init__()
        self._closing = False
        self._exit_process = exit_process
        self._shutdown_complete = False
        self._last_response: str | None = None
        self._last_citation: Citation | None = None
        self._index_dialog: ResponseDialog | None = None
        self._command_center: CommandCenter | None = None
        self._tool_requested_for_voice = False
        self._selection_worker: CaptureWorker | None = None
        self._selection_answer: SelectionWorker | None = None
        self._selection_action = ("Summarize", "")
        self._selection_until = 0.0
        self._desktop_worker: DesktopJob | None = None
        self._organizer: DesktopOrganizer | None = None
        self._agenda: AgendaWriter | None = None
        # Which island question is showing, so a late timer never withdraws a newer one.
        self._island_question = 0
        # Who asked the question on screen: "desktop" or "event".
        self._question_owner = ""
        # The calendar question the island shows: "add" before saving, "undo" just after.
        self._event_question = ""
        # When Luma last asked for approval; the answer that follows plays no second cue.
        self._asked_at = -10.0
        self._desktop_report = False
        self._desktop_voice = False
        self._desktop_kind = ""
        self._web_offline: set[str] = set()
        self._power: KeepAwake | None = None
        self._power_condition = None
        self._power_tick = QTimer(self, interval=1000)
        self._power_tick.timeout.connect(self._refresh_power)
        self._notch: StatusPill | None = None
        self._now_playing: NowPlaying | None = None
        self._windows: WindowManager | None = None
        self._selection_shortcut: Shortcut | None = None
        self._panel_shortcut: Shortcut | None = None
        self._panel_key = ""
        self._panel_shortcut_failed = False
        self._selection_key = ""
        self._selection_shortcut_failed = False
        self.selection_invoked.connect(self._capture_selected_text, Qt.ConnectionType.QueuedConnection)
        self.panel_invoked.connect(self._open_global_panel, Qt.ConnectionType.QueuedConnection)
        # Publish GUI-thread requests immediately and queue timer-thread notifications.
        self.keep_awake_changed.connect(self._power_status)
        application = QApplication.instance()
        if isinstance(application, QApplication):
            application.applicationStateChanged.connect(self._check_power_deadline)
            application.focusWindowChanged.connect(self._track_confirmation)

        self.file_worker: FileOpenWorker | None = None
        self._clarification_token = ""
        self._clarification_worker: LocalChatWorker | None = None
        self._time_picker: QDialog | None = None
        self._file_dialog: FileSelectionDialog | None = None
        self._file_context: object | None = None
        self._file_recovery: FileSearch | None = None
        self._index_stopped = False
        self.index_status = "Index not configured."
        self.index_manager = IndexManager(database_path(), self)
        self.automations = AutomationManager(self, index=self.index_manager.db_path)
        self.automations.finished.connect(self._on_center_job_finished)
        self.index_manager.status.connect(self._on_index_status)
        self.index_manager.stopped.connect(self._on_index_stopped)
        self.window_settings = WindowSettings()
        self.updates = Updates(self.window_settings.settings, self)
        self.updates.ready.connect(self._show_update_when_idle)
        self.updates.finished.connect(self._on_center_job_finished)
        self._update_notice_timer = QTimer(self)
        self._update_notice_timer.setSingleShot(True)
        self._update_notice_timer.timeout.connect(self._show_update_when_idle)
        self.feedback = InteractionFeedback(self.window_settings.settings, self)
        self.feedback.shutdown_finished.connect(self._on_center_job_finished)
        self.feedback.preferences_changed.connect(self._configure_notch)
        self.automations.task_completed.connect(self._on_task_completed)
        self.automations.task_completed.connect(self._notch_automation_completed)
        self.automations.reminder.connect(self._show_reminder)
        preferences = self.window_settings.load()
        self.response_seconds = preferences.response_seconds
        self.manager = WorkerManager(
            microphone_name=preferences.microphone_name,
            wake_word_enabled=preferences.wake_word_enabled,
            parent=self,
        )

        self.manager.play_listening_cue = lambda: self.feedback.play(Cue.LISTENING, load_timeout=95)
        self.manager.enable_wake_cue = lambda: self.feedback.sound_enabled(Cue.WAKE)
        self._configure_window(preferences.always_on_top)
        self._build_ui()
        self._configure_timer()
        self._build_menu(preferences.always_on_top, preferences.wake_word_enabled)
        self._connect_manager()
        self._build_application_menu()
        saved_shortcut = self.window_settings.settings.value(SHORTCUT_KEY, "", type=str)
        if isinstance(saved_shortcut, str) and saved_shortcut:
            self._set_selection_shortcut(saved_shortcut)
        saved_panel = self.window_settings.settings.value(PANEL_SHORTCUT, "", type=str)
        if isinstance(saved_panel, str) and saved_panel:
            self._set_panel_shortcut(saved_panel)
        # Reconcile device selection if startup detects a disconnected microphone.
        if self.context_menu.microphone_name != self.manager.microphone_name:
            self._set_microphone(self.context_menu.microphone_name)
        self.window_settings.restore_position(self)
        self._shutdown_poll = QTimer(self)
        self._shutdown_poll.setInterval(100)
        self._shutdown_poll.timeout.connect(self._finish_shutdown_if_ready)
        self._shutdown_deadline = QTimer(self)
        self._shutdown_deadline.setSingleShot(True)
        self._shutdown_deadline.setInterval(SHUTDOWN_GRACE_MS)
        self._shutdown_deadline.timeout.connect(self._shutdown_timed_out)
        QTimer.singleShot(0, self._start_services)

    def _build_application_menu(self) -> None:
        self.application_menu = QMenuBar()
        self.application_menu.setNativeMenuBar(True)
        menu = self.application_menu.addMenu("Luma")
        about = menu.addAction("About Luma")
        about.setMenuRole(QAction.MenuRole.AboutRole)
        about.triggered.connect(
            lambda: QMessageBox.about(self, "About Luma", f"Luma Assistant {RELEASE_VERSION}\nLocal voice-controlled desktop assistant")
        )
        command_center = menu.addAction("Open Luma Panel…")
        command_center.setShortcut(QKeySequence("Ctrl+Shift+Space"))
        command_center.setShortcutContext(Qt.ShortcutContext.ApplicationShortcut)
        command_center.triggered.connect(self._show_command_center)
        self.addAction(command_center)
        menu.addAction("Screen Understanding…").triggered.connect(self._show_screen_understanding)
        setup = menu.addAction("Model Setup…")
        setup.triggered.connect(lambda: ModelSetupDialog(self).exec())
        settings = menu.addAction("Setup and Indexed Folders…")
        settings.triggered.connect(self._show_setup)
        status = menu.addAction("Index Status…")
        status.triggered.connect(self._show_index_status)
        rebuild = menu.addAction("Rebuild File Index")
        rebuild.triggered.connect(lambda: self.index_manager.schedule(rebuild=True))
        cancel = menu.addAction("Cancel Indexing")
        cancel.triggered.connect(self.index_manager.cancel)
        duration_menu = menu.addMenu("Response Duration")
        group = QActionGroup(duration_menu)
        for seconds in RESPONSE_DURATIONS:
            action = duration_menu.addAction(f"{seconds} seconds" if seconds else "Until dismissed")
            action.setCheckable(True)
            action.setChecked(seconds == self.response_seconds)
            group.addAction(action)
            action.triggered.connect(lambda checked=False, value=seconds: self._set_response_seconds(value))
        dismiss = menu.addAction("Dismiss Response")
        dismiss.setShortcut(QKeySequence("Esc"))
        dismiss.triggered.connect(self._dismiss_response)
        self.addAction(dismiss)
        playback = menu.addMenu("Now Playing")
        playback.menuAction().setVisible(False)
        self._playback_menu = playback
        self._playback_actions = {}
        for label in (PLAY, PAUSE, PREVIOUS, NEXT):
            action = playback.addAction(label)
            action.triggered.connect(lambda _checked=False, selected=label: self._playback_from_menu(selected))
            self._playback_actions[label] = action
        quit_action = menu.addAction("Quit Luma")
        quit_action.setMenuRole(QAction.MenuRole.QuitRole)
        quit_action.setShortcut(QKeySequence.StandardKey.Quit)
        quit_action.triggered.connect(self._quit_luma)

    def _show_command_center(self) -> None:
        center = self._ensure_command_center()
        if center is not None:
            self.reply.hide()
            center.present()
        elif not self._closing:
            QMessageBox.warning(self, "Luma panel unavailable", "Luma could not open its local conversation storage.")

    @Slot()
    def _open_global_panel(self) -> None:
        if self._closing:
            return
        if sys.platform == "darwin":
            try:
                import_module("AppKit").NSApplication.sharedApplication().activate()
            except (ImportError, AttributeError, RuntimeError):
                pass
        self._show_command_center()

    def _ensure_command_center(self) -> CommandCenter | None:
        if self._closing:
            return None
        if self._command_center is None:
            from luma.gui.command_center import CommandCenter

            try:
                self._command_center = CommandCenter(
                    self, anchor=self.orb, automations=self.automations, configure_folders=self._show_setup,
                    feedback=self.feedback,
                    updates=self.updates,
                )
            except (OSError, sqlite3.Error):
                logging.getLogger(__name__).exception("Could not open the command center")
                return None
            self._command_center.job_finished.connect(self._on_center_job_finished)
            self._command_center.chat.talk_pressed.connect(lambda: self._start_voice(push_to_talk=True))
            self._command_center.chat.talk_released.connect(self.manager.release_voice)
            self._command_center.voice_cancel_requested.connect(self.manager.cancel_voice)
            self._command_center.voice_cancel_requested.connect(self._cancel_desktop_action)
            self._command_center.desktop_action_requested.connect(self._start_desktop_action)
            self._command_center.power_settings.start_requested.connect(self._start_power_session)
            self._command_center.power_settings.stop_requested.connect(lambda: self._request_power(False, None))
            self._refresh_power()
            self._command_center.chat.response_completed.connect(self._on_chat_completed)
            self._command_center.appearance_changed.connect(self._configure_notch)
            if sys.platform in ("darwin", "win32"):
                self._bind_notch_sources(self._command_center)
            for panel in (self._command_center.converter, self._command_center.pdf_converter, self._command_center.media):
                panel.task_completed.connect(self._on_task_completed)
            self._command_center.dismissed.connect(self._dismiss_response)
            self._command_center.dismissed.connect(self._cancel_selection)
            self._command_center.recover_file.connect(self._recover_file)
            self._command_center.files_requested.connect(self._choose_file)
            self._command_center.index_tool_requested.connect(self._on_tool_requested)
            self._command_center.desktop_organize_requested.connect(self._organize_desktop)
            self._command_center.selection_shortcut_requested.connect(self._set_selection_shortcut)
            self._command_center.selection_requested.connect(self._read_selection)
            self._command_center.panel_shortcut_requested.connect(self._set_panel_shortcut)
            self._command_center.set_panel_shortcut(self._panel_key, self._panel_shortcut_failed)
        return self._command_center

    def _bind_notch_sources(self, center: CommandCenter) -> None:
        center.chat.response_started.connect(self._notch_chat_started)
        center.chat.result_presented.connect(self._notch_chat_result)
        center.chat.job_finished.connect(lambda: self._finish_notch("chat", only_active=True))
        center.activity.connect(self._panel_activity)
        center.job_finished.connect(self._clear_finished_activity)
        self._bind_conversion_notch("image", center.converter)
        self._bind_conversion_notch("pdf", center.pdf_converter)
        self._bind_conversion_notch("media", center.media)

    @Slot(str, str, int)
    def _panel_activity(self, name: str, stage: str, count: int) -> None:
        if name not in get_args(Source):
            return
        source = cast("Source", name)
        if stage == "handoff":
            self._finish_notch(source, only_active=True)
            return
        if stage == "offline" and source in ("chat", "voice"):
            # The answer still arrives; it reports that no source could be reached.
            self._web_offline.add(source)
            return
        if (status := _ACTIVE_STAGES.get(stage)) is not None:
            self._begin_notch(source, status, total=count if stage == "reading" else 0)
        elif (status := _FINAL_STAGES.get(stage)) is not None:
            value = f"{count // 60:02d}:{count % 60:02d}" if stage == "next-event" and 0 <= count < 1440 else ""
            card = None
            if status is Status.EVENTS:
                card = ResultCard("Calendar", (f"{count} upcoming {'event' if count == 1 else 'events'}",))
            elif status is Status.NEXT_EVENT and value:
                card = ResultCard("Calendar", (f"Next event · {value}",))
            self._finish_notch(
                source, status, total=count if stage in ("files-found", "events") else 0, value=value, card=card,
            )

    @Slot()
    def _clear_finished_activity(self) -> None:
        # Panels can stop without a completion, for example on cancellation. Drop stale progress.
        center = self._command_center
        if center is None:
            return
        panels: tuple[tuple[Source, QWidget | None], ...] = (
            ("calendar", center.calendar), ("files", center.files), ("screen", center.screen_panel),
        )
        for source, panel in panels:
            if panel is not None and not panel.busy:
                self._finish_notch(source, only_active=True)

    @Slot()
    def _track_confirmation(self, _window: object = None) -> None:
        modal = QApplication.activeModalWidget()
        if isinstance(modal, QMessageBox) and len(modal.buttons()) > 1:
            self._begin_notch("confirm", Status.CONFIRMATION)
        else:
            self._finish_notch("confirm", only_active=True)

    def _bind_conversion_notch(self, source: Source, panel) -> None:
        def progress(done: int, total: int) -> None:
            selector = getattr(panel, "format", None)
            target = selector.currentText().upper() if selector is not None else ""
            value = "%" if source == "media" and total == 100 else target
            if value != "%" and not re.fullmatch(r"[A-Z0-9]{2,5}", value):
                value = ""
            self._begin_notch(source, Status.CONVERTING, done, total, value=value)

        panel.conversion_progress.connect(progress)
        panel.task_completed.connect(
            lambda success: self._finish_notch(
                source, Status.CONVERTED if success else Status.ERROR, only_active=True,
                card=panel.last_result_card if success else None,
            ),
        )
        panel.job_finished.connect(lambda: self._finish_notch(source, only_active=True))

    @Slot()
    def _configure_notch(self) -> None:
        platform = QApplication.platformName()
        enabled = (
            not self._closing and platform in ("cocoa", "windows") and island_enabled(self.window_settings.settings)
        )
        if not enabled:
            self._close_notch()
            if self._clarification_token and not self._closing:
                self._present_clarification(self._clarification_token, redisplay=True)
            return
        if self._notch is None:
            from luma.gui.status_pill import Renderer

            try:
                renderer: Renderer
                if platform == "cocoa":
                    from luma.gui.macos_notch import MacNotch

                    renderer = MacNotch(self, self.window_settings.settings, self._refresh_notch)
                else:
                    from luma.gui.windows_overlay import WindowsOverlay

                    renderer = WindowsOverlay(self, self.window_settings.settings, self._refresh_notch)
            except (ImportError, AttributeError, RuntimeError) as error:
                logging.getLogger(__name__).warning("Dynamic Island initialization failed (%s)", type(error).__name__)
                return
            self._notch = StatusPill(renderer, self)
            self._notch.action_chosen.connect(self._island_action)
            if self._now_playing is None:
                self._now_playing = NowPlaying(self.window_settings.settings, platform, self)
                self._now_playing.changed.connect(self._update_playback_menu)
            media = self._now_playing
            media.changed.connect(self._notch.playback)
            self._notch.playback_action.connect(media.send)
            if hasattr(renderer, "on_suspend"):
                renderer.on_suspend = media.suspend  # type: ignore[attr-defined]
            media.suspend(False)
        settings = self.window_settings.settings
        self._notch.set_prefs(tasks=preference_enabled(settings, TASKS), controls=preference_enabled(settings, CONTROLS))
        if self._now_playing is not None:
            self._now_playing.configure()
            self._update_playback_menu(self._now_playing.current)
        self._refresh_notch()
        self._refresh_power()
        if self._clarification_token:
            self._present_clarification(self._clarification_token, redisplay=True)

    def _refresh_notch(self) -> None:
        if self._notch is not None:
            self._notch.refresh(public_results=self._public_notch_results())
            if (self._clarification_token and not self._notch.choices_visible("clarification")
                    and (self._command_center is None or not self._command_center.question_banner.isVisible())):
                self._present_clarification(self._clarification_token, redisplay=True)

    def _update_playback_menu(self, media: Playback | None) -> None:
        controls = preference_enabled(self.window_settings.settings, CONTROLS)
        available = media.actions if media is not None and controls else ()
        if hasattr(self, "_playback_menu"):
            self._playback_menu.menuAction().setVisible(bool(available))
            for name, action in self._playback_actions.items():
                action.setVisible(name in available)

    def _playback_from_menu(self, action: str) -> None:
        monitor = self._now_playing
        if monitor is not None and monitor.current is not None:
            monitor.send(monitor.current.key, action, None)

    def _close_notch(self) -> None:
        if self._now_playing is not None:
            if self._notch is not None:
                self._now_playing.changed.disconnect(self._notch.playback)
            self._now_playing.suspend(True)
            if self._closing:
                self._now_playing.close()
        if self._notch is not None:
            self._notch.close()
            self._notch.deleteLater()
            self._notch = None

    def _begin_notch(self, source: Source, status: Status, done: int = 0, total: int = 0, value: str = "") -> None:
        if self._notch is not None and not self._closing:
            self._notch.begin(source, status, done, total, value)

    def _finish_notch(
        self, source: Source, status: Status | None = None, *, only_active: bool = False, total: int = 0, value: str = "",
        text: str = "", card: ResultCard | None = None,
    ) -> None:
        if self._notch is not None and not self._closing:
            self._notch.finish(
                source, status, only_active=only_active, total=total, value=value,
                text=text if text and self._public_notch_results() else "", card=card,
            )

    def _public_notch_results(self) -> bool:
        return self.window_settings.settings.value(PILL_PUBLIC_RESULTS, False, type=bool) is True

    @Slot()
    def _notch_chat_started(self) -> None:
        self._web_offline.discard("chat")
        self.feedback.play(Cue.ACCEPTED)
        self._begin_notch("chat", Status.UNDERSTANDING)

    @Slot(bool)
    def _notch_automation_completed(self, success: bool) -> None:
        self._finish_notch("automation", Status.AUTOMATION if success else Status.ERROR)

    @Slot(str)
    def _set_panel_shortcut(self, key: str) -> None:
        if self._closing:
            return
        from luma.selection.shortcut import register

        try:
            if key != self._panel_key:
                replacement = register(key, self.panel_invoked.emit, purpose="panel") if key else None
                if self._panel_shortcut is not None:
                    self._panel_shortcut.close()
                self._panel_shortcut, self._panel_key = replacement, key
            self._panel_shortcut_failed = False
        except (OSError, ValueError, ImportError):
            self._panel_shortcut_failed = True
        self.window_settings.settings.setValue(PANEL_SHORTCUT, self._panel_key)
        if self._command_center is not None:
            self._command_center.set_panel_shortcut(self._panel_key, self._panel_shortcut_failed)

    @Slot(str)
    def _set_selection_shortcut(self, key: str) -> None:
        if self._closing:
            return
        from luma.selection.shortcut import register

        try:
            if key != self._selection_key:
                replacement = register(key, self.selection_invoked.emit) if key else None
                if self._selection_worker is not None:
                    self._selection_worker.requestInterruption()
                if self._selection_shortcut is not None:
                    self._selection_shortcut.close()
                self._selection_shortcut, self._selection_key = replacement, key
            self._selection_shortcut_failed = False
        except (OSError, ValueError, ImportError):
            self._selection_shortcut_failed = True
        self.window_settings.settings.setValue(SHORTCUT_KEY, self._selection_key)
        if self._selection_shortcut_failed and self._command_center is not None:
            self._command_center.show_status("The selection shortcut is unavailable. Choose another in Settings.")

    @Slot()
    def _cancel_selection(self) -> None:
        self._selection_until = 0.0
        for worker in (self._selection_worker, self._selection_answer):
            if worker is not None:
                worker.requestInterruption()

    @Slot()
    def _capture_selected_text(self) -> None:
        if self._selection_key:
            action = self._selection_action if monotonic() < self._selection_until else ("Summarize", "")
            self._read_selection(":".join(action))

    @Slot(str)
    def _read_selection(self, query: str) -> None:
        if self._closing or self._selection_worker is not None or self._selection_answer is not None:
            return
        from luma.gui.selected_text import CaptureWorker, approved_apps

        action, _, language = query.partition(":")
        self._selection_action = (action, language)
        self._selection_until = monotonic() + 60
        provider = None
        try:
            if sys.platform == "win32":
                import_module("comtypes")  # Initialize before the worker opens its own COM apartment.
            elif sys.platform == "darwin":
                from luma.screen.macos import front_window
                from luma.selection.macos import MacSelection

                window = front_window()
                if window is not None:
                    provider = MacSelection(window[0])
        except (ImportError, OSError, RuntimeError, AttributeError):
            self._selection_result("", "Selection is unavailable. Paste the passage in Assistant.")
            return
        worker = CaptureWorker(approved_apps(self.window_settings.settings), self, provider)
        self._selection_worker = worker
        self._begin_notch("selection", Status.SELECTED_TEXT)
        worker.completed.connect(self._selection_captured)
        worker.finished.connect(self._selection_finished)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    @Slot(object)
    def _selection_captured(self, capture: Capture) -> None:
        from luma.gui.selected_text import (
            APPROVALS_KEY,
            STATUS_TEXT,
            SelectionWorker,
            approved_apps,
        )
        from luma.selection import Status as SelectionStatus
        from luma.selection.actions import Action, Language, messages_for

        if self._closing or self._selection_worker is None or self._selection_worker.isInterruptionRequested():
            return
        center = self._ensure_command_center()
        if center is None:
            return
        settings = self.window_settings.settings
        if capture.status is SelectionStatus.APP_APPROVAL and capture.source is not None:
            source = capture.source

            def approve() -> None:
                if self._closing or monotonic() >= self._selection_until:
                    center.show_status("The selection request expired. Select the text again.")
                    return
                settings.setValue(APPROVALS_KEY, sorted(approved_apps(settings) | {source.identifier}))
                center.show_status("App approved. Repeat your request to read the selection.")

            self._finish_notch("selection", Status.CONFIRMATION)
            center.select(center.chat)
            center.show_status(f"Allow Luma to read explicit selections in {source.name}?", action=("Approve", approve))
            center.present(activate=False)
            return
        if capture.status is SelectionStatus.PERMISSION and sys.platform == "darwin":
            from luma.selection.macos import request_accessibility

            def request_access() -> None:
                try:
                    request_accessibility()
                except (ImportError, OSError, RuntimeError):
                    center.show_status("Open Privacy & Security to grant Accessibility access.")

            center.select(center.chat)
            center.show_status("Allow Accessibility access to read selected text.",
                               action=("Request access", request_access))
            center.present(activate=False)
            return
        if capture.status is not SelectionStatus.OK:
            message = STATUS_TEXT.get(capture.status, "No readable selection. Select or paste the passage in Assistant.")
            if self._selection_key:
                shortcut = ("⌘⇧" if sys.platform == "darwin" else "Ctrl+Shift+") + self._selection_key
                message += f" In the source app, use {shortcut} to retry."
            self._selection_result("", message)
            return
        action, language = self._selection_action
        messages = messages_for(Action(action), capture.text, language=Language(language) if language else None)
        worker = SelectionWorker(messages, self)
        self._selection_answer = worker
        worker.completed.connect(self._selection_result)
        worker.finished.connect(self._selection_answer_finished)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    @Slot(str, str)
    def _selection_result(self, result: str, error: str) -> None:
        if self._closing:
            return
        center = self._ensure_command_center()
        if center is not None:
            self.reply.hide()
            center.select(center.chat)
            center.show_status("")
            center.chat.show_orb_result(result or error, recoverable=False, heading="Selected content")
            center.present(activate=False)
        self._finish_notch("selection", Status.ERROR if error else Status.DONE)
        self.feedback.play(Cue.ERROR if error else Cue.RESPONSE)

    @Slot()
    def _selection_finished(self) -> None:
        self._selection_worker = None
        if self._selection_answer is None:
            self._finish_notch("selection", only_active=True)
        self._on_center_job_finished()

    @Slot()
    def _selection_answer_finished(self) -> None:
        self._selection_answer = None
        self._finish_notch("selection", only_active=True)
        self._on_center_job_finished()

    def _on_tool_requested(self, tool: str) -> None:
        if self._closing:
            return
        if tool.startswith("clarification:"):
            token = tool.split(":", 1)[1]
            self._present_clarification(token)
            worker = self.manager.voice_worker if self.sender() is self.manager else None
            if worker is not None and worker.selection_context is None and token != worker.clarification_token:
                QTimer.singleShot(460, self, lambda: self._listen_for_clarification(token))
            return
        if tool.startswith("clarification-clear:"):
            self._clear_clarification(tool.split(":", 1)[1])
            return
        if tool == "maintenance-desktop":
            self._organize_desktop()
            return
        if tool.startswith("calendar-add:"):
            sender = self.sender()
            from_voice = sender is self.manager
            worker = self.manager.voice_worker if from_voice else None
            spoken = from_voice and (worker is None or worker.audio is None)
            trusted = spoken or (
                self._command_center is not None and sender is self._command_center
            ) or (self._clarification_worker is not None and sender is self._clarification_worker)
            self._propose_event(tool.removeprefix("calendar-add:"), spoken=spoken, trusted=trusted)
            return
        if tool.startswith("calendar-answer:"):
            self._answer_event(tool.removeprefix("calendar-answer:"))
            return
        if tool == "index-setup":
            if not self._closing:
                self._show_setup()
            return
        if tool == "index-updated":
            # Refresh folder watchers and the index status after a requested scan.
            self.index_manager.schedule(resume=True)
            return
        if tool.startswith("selection:") or tool == "selected-summary":
            self._return_to_idle()
            self._read_selection(tool.removeprefix("selection:") if tool.startswith("selection:") else "Summarize:")
            return
        if tool.startswith(("window:", "diagnostics:")):
            self._start_desktop_action(tool, voice=True)
            return
        if (tool in ("converter", "calendar", "calendar-today", "calendar-tomorrow", "calendar-connect")
                or tool.startswith(("clipboard-", "screen-", "maintenance-", "convert:", "files:"))) and not self._closing:
            center = self._ensure_command_center()
            if center is not None:
                self.reply.hide()
                self._tool_requested_for_voice = True
                center.open_tool(tool)
                if tool.startswith("files:"):
                    self._finish_notch("voice", only_active=True)
                center.present(activate=False)

    @Slot(str)
    def _present_clarification(self, token: str, *, redisplay: bool = False) -> None:
        pending = clarifications.current()
        if pending is None or pending.token != token:
            return
        if self._clarification_token and self._clarification_token != token:
            self._clear_clarification(self._clarification_token)
        self._clarification_token = token
        self._asked_at = monotonic()
        shown = self._notch is not None and self._notch.ask(
            "clarification", ResultCard(pending.question, pending.detail), pending.actions,
        )
        center = self._command_center if shown else self._ensure_command_center()
        if center is not None:
            center.show_clarification(pending, self._choose_clarification)
            if not shown:
                center.select(center.chat)
                center.present(activate=False)
        if not redisplay:
            self.feedback.play(Cue.ATTENTION)
            delay = max(1, round((pending.expires - monotonic()) * 1000) + 1)
            QTimer.singleShot(delay, self, lambda: self._expire_clarification(token))

    def _listen_for_clarification(self, token: str) -> None:
        current = clarifications.current()
        if self._closing or current is None or current.token != token:
            return

        def accept(transcript: str) -> bool:
            current = clarifications.current()
            return bool(current is not None and current.token == token and (
                normalize(transcript) in CANCEL or current.answer(transcript) is not None
            ))

        self.manager.listen_for_answer(accept, clarification_token=token)

    def _expire_clarification(self, token: str) -> None:
        if clarifications.current() is None:
            self._clear_clarification(token)

    def _clear_clarification(self, token: str) -> None:
        if token != self._clarification_token:
            return
        self._clarification_token = ""
        self.manager.stop_answer(token)
        if self._time_picker is not None:
            self._time_picker.reject()
        self._finish_notch("clarification")
        if self._command_center is not None:
            self._command_center.show_clarification(None, self._choose_clarification)

    def _choose_clarification(self, token: str, action: str) -> None:
        pending = clarifications.current()
        if self._closing or pending is None or pending.token != token or self._clarification_worker is not None:
            return
        edit = next((choice.editor for choice in pending.choices if choice.label == action), "")
        if edit in {"file", "folder"}:
            if edit == "file":
                selected, _ = QFileDialog.getOpenFileName(self, action)
            else:
                selected = QFileDialog.getExistingDirectory(self, action)
            if selected:
                self._choose_clarification(token, selected)
            return
        if edit == "time":
            if self._time_picker is not None:
                self._time_picker.raise_()
                return
            editor = QDialog(self)
            editor.setWindowTitle(action)
            editor.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            form = QVBoxLayout(editor)
            clock = QTimeEdit(editor)
            clock.setAccessibleName(action)
            clock.setDisplayFormat("HH:mm")
            form.addWidget(clock)
            buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
            buttons.accepted.connect(editor.accept)
            buttons.rejected.connect(editor.reject)
            form.addWidget(buttons)

            def done(result: int) -> None:
                self._time_picker = None
                if result == QDialog.DialogCode.Accepted:
                    self._choose_clarification(token, clock.time().toString("HH:mm"))

            editor.finished.connect(done)
            self._time_picker = editor
            editor.open()
            return

        worker = LocalChatWorker(action, (), self, clarification_token=token)
        self._clarification_worker = worker
        worker.tool_requested.connect(self._on_tool_requested)
        worker.answer_ready.connect(self._clarification_result)
        worker.failed.connect(self._on_voice_error)
        worker.finished.connect(self._clarification_finished)
        worker.start()

    @Slot(str)
    def _clarification_result(self, result: str) -> None:
        if not self._closing:
            self._display_result(result)
            if result == "Request cancelled.":
                self.feedback.play(Cue.CANCELLED)

    @Slot()
    def _clarification_finished(self) -> None:
        worker, self._clarification_worker = self._clarification_worker, None
        if worker is not None:
            worker.deleteLater()
        self._on_center_job_finished()

    def _start_desktop_action(self, tool: str, *, voice: bool = False) -> None:
        from luma.gui.desktop_job import DesktopJob

        if self._closing:
            return
        diagnostic = tool.startswith("diagnostics:")
        if diagnostic:
            from luma.diagnostics import parse as parse_diagnostic
            from luma.diagnostics import session_request

            original, _, answer = tool.removeprefix("diagnostics:").partition(" || ")
            measurement = parse_diagnostic(original)
            if measurement is None:
                self._display_result("That system action is unavailable.")
                return
            if measurement.kind in {"keep", "stop", "power-status"}:
                if voice:
                    self._finish_notch("voice")
                if measurement.kind == "power-status":
                    self._power_result(self._power_label() or "Keep Awake is inactive.")
                elif measurement.kind == "stop":
                    self._request_power(False, None)
                else:
                    reply = session_request(answer) if answer else None
                    if reply is not None:
                        measurement = replace(
                            reply, closed_lid=measurement.closed_lid or reply.closed_lid,
                            display=measurement.display if reply.display is None else reply.display,
                        )
                    self._start_power_session(measurement)
                return
            from luma.diagnostics.measure import report

            def operation(cancelled):
                return report(measurement.kind, cancelled)
        else:
            from luma.window_management import WindowManager, parse

            request = parse(tool.removeprefix("window:"))
            if request is None:
                self._display_result("That window action is unavailable.")
                return
            if self._windows is None:
                self._windows = WindowManager()
            manager = self._windows

            def operation(cancelled):
                return manager.execute(request, cancelled)
        if self._desktop_worker is not None:
            self._display_result("Wait for the current desktop action to finish.")
            if voice:
                self._finish_notch("voice", Status.ERROR)
            return
        self._desktop_report = diagnostic
        self._desktop_voice = voice
        self._desktop_kind = measurement.kind if diagnostic else "window"
        self._begin_notch("desktop", Status.SYSTEM_CHECK if diagnostic else Status.WINDOWS)
        worker = DesktopJob(operation, self)
        self._desktop_worker = worker
        worker.completed.connect(self._desktop_result)
        worker.finished.connect(self._desktop_finished)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    @Slot(str, str)
    def _desktop_result(self, result: str, error: str) -> None:
        if self._closing:
            return
        self._display_result(result)
        center = self._command_center
        if (self._desktop_report and center is not None and center.isVisible() and center.pages.isVisible()
                and center.is_selected(center.chat)):
            center.chat.show_orb_result(result, recoverable=False, heading="System diagnostics")
        self.feedback.play(Cue.ERROR if error else Cue.TASK)
        battery = re.search(r"\b(100|[1-9]?[0-9])\s?%", result) if self._desktop_kind == "battery" and not error else None
        status, value = (Status.ERROR, "") if error else (Status.BATTERY, f"{battery[1]}%") if battery else (Status.DONE, "")
        if self._desktop_voice:
            self._finish_notch("desktop", only_active=True)
            self._finish_notch("voice", Status.READY if status is Status.DONE else status, value=value)
        else:
            self._finish_notch("desktop", status, value=value)
        if error == "accessibility" and sys.platform == "darwin":
            from luma.window_management.macos import request_permission

            answer = QMessageBox.question(
                self, "Window management needs Accessibility",
                "Allow Luma to request Accessibility access for the selected window action? "
                "After granting access, repeat the command.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
            )
            if answer == QMessageBox.StandardButton.Yes:
                request_permission()

    def _power_result(self, message: str, *, error: bool = False) -> None:
        self._display_result(message)
        center = self._command_center
        if center is not None and center.isVisible():
            if error or not center.is_selected(center.power_settings):
                center.show_status(message)
            else:
                center.show_status("")
            if center.is_selected(center.chat):
                center.chat.show_orb_result(message, recoverable=False, heading="Keep Awake")
        if error:
            self.feedback.play(Cue.ERROR)

    def _request_power(self, start: bool, duration: int | None) -> None:
        from luma.diagnostics import Request
        from luma.diagnostics.power import PowerError

        if start:
            self._start_power_session(Request("keep", duration))
            return
        try:
            stopped = self._power is not None and self._power.stop()
        except PowerError as error:
            self._power_result(str(error), error=True)
        else:
            self._power_result("Keep Awake stopped." if stopped else "Keep Awake is inactive.")

    @Slot(object)
    def _start_power_session(self, request: PowerRequest) -> None:
        from luma.diagnostics.power import (
            KeepAwake,
            PowerError,
            Session,
            application_condition,
            until_seconds,
        )

        settings = self.window_settings.settings
        system = request.display is False or settings.value("awake/system", True, type=bool) is True
        display = settings.value("awake/display", False, type=bool) is True if request.display is None else request.display
        ac_only = settings.value("awake/ac", False, type=bool) is True
        battery = settings.value("awake/battery", 20, type=int)
        seconds, label = request.seconds, "Indefinitely"
        condition = tracked = None
        try:
            if request.session == "until":
                seconds = until_seconds(request.target.casefold().removeprefix("until "))
                if seconds is None:
                    raise PowerError("Choose a future time within 48 hours, such as 18:30 or tomorrow morning.")
            elif request.session == "application":
                if not request.target:
                    raise PowerError("Enter the name of a running application.")
                condition = application_condition(request.target)
                label = f"While {request.target} runs"
            elif request.session in {"task", "download"}:
                tracked = self._track_power_operation(download=request.session == "download")
                if tracked is None:
                    raise PowerError("Start a Luma update download first." if request.session == "download"
                                     else "Start a supported Luma task, such as a conversion, first.")
                flag = Event()
                flag.set()
                condition = flag.is_set
                tracked = (tracked, flag)
                label = "Luma update download" if request.session == "download" else "Luma task"
            elif seconds is None and request.session != "indefinite":
                raise PowerError("Choose a duration or an indefinite session.")
            if request.closed_lid and sys.platform != "darwin":
                raise PowerError("Windows lid behavior is managed by your system power settings.")
            if self._power is None:
                self._power = KeepAwake(self.keep_awake_changed.emit)
            self._power.start_session(Session(
                seconds, system, display, ac_only, min(90, max(10, battery if isinstance(battery, int) else 20)),
                request.closed_lid, label, condition,
            ))
            self._power_condition = tracked
        except (OSError, PowerError) as error:
            self._power_result(str(error), error=True)
            return
        message = self._power_label()
        message += ". Display sleep prevented." if display else ". The display can sleep."
        if request.closed_lid:
            message += " Keep the closed Mac ventilated and out of bags or sleeves."
        self._power_result(message)
        if request.display is False:
            session = self._power.session
            QTimer.singleShot(350, self, lambda: self._sleep_display(session))

    def _sleep_display(self, expected: object) -> None:
        if self._closing or self._power is None or expected is None or self._power.session is not expected:
            return
        if sys.platform == "darwin":
            started, _ = QProcess.startDetached("/usr/bin/pmset", ["displaysleepnow"])
            if not started:
                self._power_result("macOS could not turn off the display. Keep Awake is active.", error=True)
        elif sys.platform == "win32":
            from luma.diagnostics.power import PowerError
            from luma.diagnostics.windows import sleep_display

            try:
                sleep_display(int(self.winId()))
            except PowerError as error:
                self._power_result(str(error), error=True)

    def _track_power_operation(self, *, download: bool):
        if download:
            worker = self.updates.worker
            if worker is not None and worker.release is not None:
                return lambda: self.updates.worker is worker
            return None
        center = self._command_center
        if center is None:
            return None
        panel = next((panel for panel in (center.converter, center.pdf_converter, center.media, center.files)
                      if panel.busy), None)
        return (lambda: panel.busy) if panel is not None else None

    def _power_label(self) -> str:
        if self._power is None:
            return ""
        deadline = self._power.deadline
        if deadline is not None:
            minutes = max(0, int((deadline - time() + 59) // 60))
            hours, minutes = divmod(minutes, 60)
            remaining = f"{hours}h {minutes:02d}m" if hours else f"{minutes}m"
            return f"Keep Awake · {remaining} remaining"
        if (session := self._power.session) is not None:
            return f"Keep Awake · {session.label}"
        return ""

    def _refresh_power(self) -> None:
        if self._power_condition is not None:
            running, flag = self._power_condition
            if not running():
                flag.clear()
        label = self._power_label()
        self.keep_awake_label.setVisible(bool(label))
        if label:
            self.keep_awake_label.setText(label)
            self._style_floating_labels()
        if self._notch is not None:
            self._notch.awake(label)
        if self._command_center is not None:
            session = self._power.session if self._power is not None else None
            conditions = ""
            if session is not None:
                conditions = f"Battery cutoff {session.battery_minimum}%"
                if session.ac_only or session.closed_lid:
                    conditions += " · External power required"
                if session.closed_lid:
                    conditions += " · External display required"
                conditions += " · Display sleep prevented" if session.display else " · Display can sleep"
            self._command_center.power_settings.show_session(label, conditions, active=bool(label))

    @Slot(object, str)
    def _power_status(self, deadline: float | None, message: str) -> None:
        if self._closing or (self._power is not None and self._power.deadline != deadline):
            return
        was_active = self._power_tick.isActive()
        self._refresh_power()
        active = bool(self._power_label())
        if active and not was_active:
            self._power_tick.start()
        elif not active:
            self._power_tick.stop()
            self._power_condition = None
        if active != was_active:
            self.feedback.play(Cue.AWAKE_START if active else Cue.AWAKE_END)
        if message:
            self._power_result(message, error=active)

    @Slot(Qt.ApplicationState)
    def _check_power_deadline(self, state: Qt.ApplicationState) -> None:
        if state == Qt.ApplicationState.ApplicationActive and self._power is not None:
            self._power.stop_if_expired()

    @Slot()
    def _cancel_desktop_action(self) -> None:
        if self._desktop_worker is not None:
            self._desktop_worker.requestInterruption()
            if self._desktop_voice:
                self._finish_notch("voice")

    @Slot()
    def _organize_desktop(self) -> None:
        """Propose a plan for the Desktop; nothing moves until the user approves it."""
        if self._closing:
            return
        if self._organizer is None:
            from luma.gui.desktop_organizer import DesktopOrganizer

            organizer = self._organizer = DesktopOrganizer(self)
            organizer.proposed.connect(self._desktop_proposed)
            organizer.tidy.connect(self._desktop_tidy)
            organizer.organized.connect(self._desktop_organized)
            organizer.restored.connect(self._desktop_restored)
            organizer.failed.connect(self._desktop_failed)
            organizer.expired.connect(self._desktop_expired)
        if not self._organizer.start():
            self._display_result("Luma is still working on your Desktop.")
            return
        self._withdraw_question()
        self._begin_notch("desktop", Status.ORGANIZING)

    def _ask(self, title: str, rows: tuple[str, ...], actions: tuple[str, ...], *, timeout_ms: int = 0,
             owner: str = "desktop") -> bool:
        if self._notch is None or self._closing or not self._notch.ask("approval", ResultCard(title, rows), actions):
            return False
        self._question_owner = owner
        self._island_question += 1
        if timeout_ms:
            question = self._island_question
            QTimer.singleShot(timeout_ms, self, lambda: self._withdraw_question(question))
        return True

    def _withdraw_question(self, question: int | None = None) -> None:
        if question is None or question == self._island_question:
            self.manager.stop_answer()
            self._event_question = ""
            agenda_answer.close()
            self._island_question += 1
            self._finish_notch("approval")

    @Slot(object)
    def _desktop_proposed(self, proposal: Proposal) -> None:
        self._finish_notch("desktop", only_active=True)
        rows = proposal.summary()
        self.feedback.play(Cue.ATTENTION)
        if self._ask("Organize your Desktop?", rows, ("Approve", "Review", "Cancel")):
            sentence = ": ".join(rows[:2]) + "." + "".join(f" {row}." for row in rows[2:])
            self._display_result(f"{sentence} Approve in the Dynamic Island, or choose Review to see every file first.")
        else:
            plan = self._organizer.take() if self._organizer is not None else None
            if plan is not None:
                self._review_desktop_plan(plan)

    def _review_desktop_plan(self, plan: Plan) -> None:
        center = self._ensure_command_center()
        if center is not None:
            self.reply.hide()
            center.review_desktop(plan)
            center.present()

    @Slot(str, str)
    def _island_action(self, source: str, action: str) -> None:
        if self._closing:
            return
        if source == "clarification":
            self._choose_clarification(self._clarification_token, action)
            return
        if source != "approval":
            return
        self.feedback.haptic_click()
        if self._question_owner == "event":
            self._withdraw_question()
            self._event_action(action)
            return
        organizer = self._organizer
        self._withdraw_question()
        if organizer is None:
            return
        if action == "Approve":
            if organizer.approve():
                self.feedback.play(Cue.APPROVED)
                self._begin_notch("desktop", Status.ORGANIZING_FILES)
            else:
                self._display_result("That plan expired. Ask Luma to organize your Desktop again.")
        elif action == "Review":
            plan = organizer.take()
            if plan is not None:
                self._review_desktop_plan(plan)
        elif action == "Undo":
            if organizer.undo():
                self._begin_notch("desktop", Status.ORGANIZING_FILES)
        elif action == "Cancel":
            self.feedback.play(Cue.CANCELLED)
            organizer.discard()
            self._display_result("Okay. Nothing on your Desktop moved.")

    def _agenda_writer(self) -> AgendaWriter:
        if self._agenda is None:
            from luma.gui.agenda_writer import AgendaWriter

            writer = self._agenda = AgendaWriter(self)
            writer.added.connect(self._event_added)
            writer.removed.connect(self._event_removed)
            writer.failed.connect(self._event_failed)
            writer.expired.connect(self._event_expired)
        return self._agenda

    def _propose_event(self, payload: str, *, spoken: bool = False, trusted: bool = False) -> None:
        import json

        from luma.agenda import compose
        from luma.agenda.sources import DIRECT_CREATION_KEY, new_event_page
        from luma.gui.agenda_writer import proposal_from

        if self._closing:
            return
        try:
            proposal = proposal_from(json.loads(payload))
        except (ValueError, TypeError):
            logging.getLogger(__name__).warning("Ignored an unreadable calendar proposal")
            return
        if proposal.target.kind == "browser":
            # A read-only connection: Google Calendar's own page asks the user to save the event.
            if not QDesktopServices.openUrl(QUrl(new_event_page(proposal.draft))):
                self._display_result("Couldn't open your browser. Check your default browser and try again.")
            return
        writer = self._agenda_writer()
        if writer.busy:
            self._display_result("Luma is still saving the last calendar change. Try again in a moment.")
            return
        if not writer.propose(proposal):
            return
        self._withdraw_question()
        if (trusted and proposal.direct and proposal.request_id and proposal.draft.repeat is None
                and self.window_settings.settings.value(DIRECT_CREATION_KEY, True, type=bool) is True):
            self._asked_at = monotonic()
            self._display_result("Kalendereintrag wird erstellt…" if proposal.draft.german
                                 else "Adding the event to Calendar…")
            self._event_action("Add")
            return
        rows = compose.draft_rows(proposal.draft, proposal.target.name)
        german = proposal.draft.german
        title = "In den Kalender eintragen?" if german else "Add to Calendar?"
        actions = ("Eintragen", "Abbrechen") if german else ("Add", "Cancel")
        self.feedback.play(Cue.ATTENTION)
        self._asked_at = monotonic()
        if self._ask(title, rows, actions, owner="event"):
            self._event_question = "add"
            agenda_answer.ask("add", proposal.draft.title, german=german)
            if spoken:
                # A spoken request can be answered the same way, without the wake word.
                self.manager.listen_for_answer(lambda text: agenda_answer.parse(text) is not None)
            return
        # Without the island, the same question appears as a dialog.
        QTimer.singleShot(0, self, lambda: self._confirm_event_in_dialog(proposal))

    def _confirm_event_in_dialog(self, proposal: EventProposal) -> None:
        from luma.agenda import compose

        writer = self._agenda
        if writer is None or writer.pending is not proposal or self._closing:
            return
        dialog = QMessageBox(self)
        german = proposal.draft.german
        dialog.setWindowTitle("In den Kalender eintragen" if german else "Add to Calendar")
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        title, when, calendar = compose.draft_rows(proposal.draft, proposal.target.name)
        dialog.setText(f"{title}\n{when}\n{calendar}")
        add = dialog.addButton("Eintragen" if german else "Add", QMessageBox.ButtonRole.AcceptRole)
        dialog.addButton("Abbrechen" if german else "Cancel", QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(add)
        dialog.exec()
        if writer.pending is proposal:
            self._event_action("Add" if dialog.clickedButton() is add else "Cancel")

    def _answer_event(self, choice: str) -> None:
        """Carry out “yes”, “no” or “undo”, spoken or typed, as if its island button was chosen."""
        action = {"add": "Add", "cancel": "Cancel", "undo": "Undo"}.get(choice)
        question = self._event_question
        if self._closing or action is None or not question or (choice == "undo") != (question == "undo"):
            return
        self._withdraw_question()
        # The reply to the answer already says what happens, so a cancellation isn't announced twice.
        self._event_action(action, announce=False)

    def _event_action(self, action: str, *, announce: bool = True) -> None:
        writer = self._agenda
        if writer is None:
            return
        if action in ("Add", "Eintragen"):
            german = writer.pending.draft.german if writer.pending is not None else False
            reviewed = writer.pending is not None and not writer.pending.direct
            if writer.approve():
                if reviewed:
                    self.feedback.play(Cue.APPROVED)
                self._begin_notch("calendar", Status.ADDING_EVENT)
            else:
                self._display_result("Diese Anfrage ist abgelaufen. Sag es bitte noch einmal." if german
                                     else "That request expired. Ask Luma to add the event again.")
        elif action in ("Undo", "Rückgängig"):
            if writer.undo():
                self._begin_notch("calendar", Status.ADDING_EVENT)
        elif action in ("Cancel", "Abbrechen"):
            german = writer.pending.draft.german if writer.pending is not None else False
            writer.discard()
            if announce:
                self._display_result("Okay, nichts eingetragen." if german
                                     else "Okay. Nothing was added to your calendar.")

    @Slot(object, object)
    def _event_added(self, proposal: EventProposal, saved: Saved) -> None:
        from luma.agenda import compose

        self._finish_notch("calendar", only_active=True)
        title, when, _calendar = compose.draft_rows(proposal.draft, saved.calendar)
        german = proposal.draft.german
        heading = "Eingetragen" if german else "Added to Calendar"
        actions = ("Rückgängig", "Fertig") if german else ("Undo", "Done")
        if self._ask(heading, (title, when, saved.calendar), actions, timeout_ms=10_000, owner="event"):
            self._event_question = "undo"
            agenda_answer.ask("undo", title, german=german)
        else:
            self._finish_notch("calendar", Status.DONE, card=ResultCard(heading, (title, when)))
        message = (f"Eingetragen: „{title}“, {when}, in {saved.calendar}." if german
                   else f"Added “{title}” on {when} to {saved.calendar}.")
        self._display_result(message, action=(actions[0], lambda: self._undo_added_event(saved)))
        self.feedback.play(Cue.TASK)

    def _undo_added_event(self, saved: Saved) -> None:
        writer = self._agenda
        if writer is not None and writer.last is not None and writer.last[1] == saved and not writer.busy:
            if self._event_question == "undo":
                self._withdraw_question()
            self._event_action("Undo")

    @Slot(object)
    def _event_removed(self, proposal: EventProposal) -> None:
        self._finish_notch("calendar", only_active=True)
        german = proposal.draft.german
        heading = "Entfernt" if german else "Removed"
        self._finish_notch("calendar", Status.DONE, card=ResultCard(heading, (proposal.draft.title,)))
        self._display_result(f"„{proposal.draft.title}“ wurde wieder entfernt." if german
                             else f"Removed “{proposal.draft.title}” from your calendar.")
        self.feedback.play(Cue.TASK)

    @Slot(str)
    def _event_failed(self, error: str) -> None:
        self._withdraw_question()
        self._finish_notch("calendar", Status.ERROR)
        self._display_result(error)
        self.feedback.play(Cue.ERROR)

    @Slot()
    def _event_expired(self) -> None:
        if self._question_owner == "event":
            self._withdraw_question()

    @Slot()
    def _desktop_tidy(self) -> None:
        self._finish_notch("desktop", Status.DONE, card=ResultCard("Desktop is tidy", ("Nothing needs to move",)))
        self._display_result("Your Desktop is already tidy. Folders and files of an unknown kind stay where they are.")
        self.feedback.play(Cue.RESPONSE)

    @Slot(object)
    def _desktop_organized(self, outcome: Outcome) -> None:
        from luma.gui.desktop_organizer import moved_summary

        self._finish_notch("desktop", only_active=True)
        rows = moved_summary(outcome)
        if not outcome.moved:
            self._finish_notch("desktop", Status.ERROR)
            self._display_result("Nothing moved. The files changed since the plan was made. Ask again to see a fresh plan.")
            self.feedback.play(Cue.ERROR)
            return
        if not self._ask("Desktop organized", rows, ("Undo", "Done"), timeout_ms=10_000):
            self._finish_notch("desktop", Status.DONE, card=ResultCard("Desktop organized", rows))
        moved, *details = rows
        folders = f" ({details[0].replace(' · ', ', ')})" if details else ""
        skipped = "".join(f" {row}." for row in details[1:])
        self._display_result(f"Done. {moved} into folders on your Desktop{folders}.{skipped} "
                             "Choose Undo in the island to put them back.")
        self.feedback.play(Cue.TASK)

    @Slot(object)
    def _desktop_restored(self, outcome: Outcome) -> None:
        self._finish_notch("desktop", only_active=True)
        moved = len(outcome.moved)
        files = "1 file" if moved == 1 else f"{moved} files"
        self._finish_notch("desktop", Status.DONE, card=ResultCard("Undone", (f"Put {files} back",)))
        self._display_result(f"Put {files} back where they were on your Desktop.")
        self.feedback.play(Cue.TASK)

    @Slot(str)
    def _desktop_failed(self, error: str) -> None:
        self._withdraw_question()
        self._finish_notch("desktop", Status.ERROR)
        self._display_result(error)
        self.feedback.play(Cue.ERROR)

    @Slot()
    def _desktop_expired(self) -> None:
        self._withdraw_question()
        self._finish_notch("desktop", Status.CANCELLED)

    @Slot()
    def _desktop_finished(self) -> None:
        self._desktop_worker = None
        self._desktop_voice = False
        self._finish_notch("desktop", only_active=True)
        self._on_center_job_finished()

    def _show_screen_understanding(self) -> None:
        if not self._closing and (center := self._ensure_command_center()) is not None:
            self.reply.hide()
            center.show_screen("extract")

    def _show_update_when_idle(self) -> None:
        if self._closing or not self.updates.setting("notify"):
            return
        center_busy = self._command_center is not None and self._command_center.busy
        if (center_busy or self.manager.voice_worker is not None or self._clarification_token or self._event_question
                or self._desktop_worker is not None or self.orb.state is not OrbState.IDLE
                or self._notch is not None and self._notch.has_active_task):
            self._update_notice_timer.start(4000)
            return
        version = self.updates.take_notice()
        if version:
            message = f"Luma {version} is available in Settings."
            self.feedback.play(Cue.UPDATE)
            self._display_result(message)
            self._finish_notch("update", Status.READY, card=ResultCard("Luma update available", (version,)))

    def _start_services(self):
        if self._closing:
            return
        self._configure_notch()
        self.feedback.play(Cue.STARTUP)
        self.updates.start()
        if needs_setup(self.index_manager.db_path):
            self._show_setup()
        if not self._closing:
            self.automations.start()
            self.index_manager.start()
            self.manager.activate()

    def _show_setup(self):
        if self._closing or self.index_manager.worker is not None:
            QMessageBox.information(self, "File Index", "Wait for indexing to finish before changing folders.")
            return
        for widget in QApplication.allWidgets():
            if isinstance(widget, (SetupDialog, ModelSetupDialog)) and widget.isVisible():
                widget.raise_()
                return
        dialog = SetupDialog(self.index_manager.db_path, self)
        if dialog.exec() == SetupDialog.DialogCode.Accepted:
            self.index_manager.schedule(resume=True)

    def _on_index_status(self, message):
        self.index_status = message
        self.orb.setToolTip(message)
        if self._index_dialog is not None:
            self._index_dialog.output.setPlainText(message)

    def _show_index_status(self):
        if self._index_dialog is not None:
            self._index_dialog.raise_()
            return
        dialog = ResponseDialog(self.index_status, self)
        dialog.setWindowTitle("File Index")
        dialog.buttons.addButton("Cancel Indexing", QDialogButtonBox.ButtonRole.ActionRole).clicked.connect(
            self.index_manager.cancel
        )
        dialog.finished.connect(self._index_status_closed)
        self._index_dialog = dialog
        dialog.show()

    def _index_status_closed(self):
        self._index_dialog = None

    def _choose_file(self, search: FileSearch) -> None:
        if self._closing or self.file_worker is not None:
            return
        if self._file_dialog is not None:
            self._file_dialog.raise_()
            return
        self._dismiss_response()
        dialog = FileSelectionDialog(search, self)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._file_dialog = dialog
        self._file_context = object()
        self.manager.set_selection_context(self._file_context)
        dialog.listen_requested.connect(self._start_voice)
        dialog.finished.connect(lambda result: self._file_choice_finished(dialog, result))
        self._return_to_idle()
        dialog.show()

    def _file_choice_finished(self, dialog: FileSelectionDialog, result: int) -> None:
        self._file_dialog = None
        self._file_context = None
        if not self._closing:
            self.manager.set_selection_context(None)
        if self._closing or result != FileSelectionDialog.DialogCode.Accepted or dialog.selected is None:
            self._return_to_idle()
            return
        self._file_recovery = None
        worker = FileOpenWorker(dialog.selected.path, self, db_path=self.index_manager.db_path)
        self.file_worker = worker
        search = dialog.search
        worker.opened.connect(lambda path: self._remember_file_search(search, path))
        worker.result_ready.connect(self._on_result_ready)
        worker.finished.connect(self._file_open_finished)
        worker.start()

    def _remember_file_search(self, search: FileSearch, opened: Path) -> None:
        remaining = tuple(match for match in search.matches if match.path != opened)
        self._file_recovery = FileSearch(remaining) if remaining else None

    def _recover_file(self) -> None:
        if self._file_recovery is not None:
            self._choose_file(self._file_recovery)

    def _on_file_selection_voice(self, context, transcript: str) -> None:
        if self._file_dialog is not None and context is self._file_context:
            self._file_dialog.listen.setEnabled(True)
            self._file_dialog.handle_voice(transcript)
            self._return_to_idle()

    def _file_open_finished(self) -> None:
        worker = self.file_worker
        if worker is None:
            return
        self.file_worker = None
        worker.deleteLater()
        self._on_center_job_finished()

    def _on_index_stopped(self):
        self._index_stopped = True
        self._on_center_job_finished()

    def _configure_window(self, always_on_top: bool) -> None:
        self.setWindowTitle("Luma Assistant")
        self.setFixedSize(WINDOW_WIDTH, WINDOW_HEIGHT)
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint)
        self.setWindowFlag(Qt.WindowType.NoDropShadowWindowHint)
        if always_on_top:
            self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        # Scope the transparency to the orb window. An unscoped rule cascades into
        # every child panel, popup and dialog and leaves them without a background.
        self.setObjectName("lumaOrbWindow")
        self.setStyleSheet("QMainWindow#lumaOrbWindow { background: transparent; }")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def _build_ui(self) -> None:
        central = QWidget()
        central.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(0, 4, 0, 4)
        layout.setSpacing(0)

        self.orb = OrbWidget()
        self.orb.clicked.connect(self._start_voice)
        layout.addWidget(self.orb, alignment=Qt.AlignmentFlag.AlignCenter)

        self.status_label = QLabel()
        self.status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        font = QFont(QApplication.font())
        font.setPointSizeF(12.0)
        font.setWeight(QFont.Weight.Normal)
        self.status_label.setFont(font)
        self.status_label.hide()
        layout.addWidget(self.status_label, alignment=Qt.AlignmentFlag.AlignCenter)
        self.keep_awake_label = QLabel()
        tag_font = QFont(font)
        tag_font.setPointSizeF(9.0)
        self.keep_awake_label.setFont(tag_font)
        self.keep_awake_label.setTextFormat(Qt.TextFormat.PlainText)
        self.keep_awake_label.setAccessibleName("Keep Awake status")
        self.keep_awake_label.setToolTip("Luma's temporary idle-sleep request. The display can still sleep.")
        self.keep_awake_label.hide()
        layout.addWidget(self.keep_awake_label, alignment=Qt.AlignmentFlag.AlignCenter)
        self._style_floating_labels()
        self.reply = OrbReply(self, self.orb)
        self.reply.details_requested.connect(self._show_last_result)
        self.reply.dismissed.connect(self._dismiss_response)

    def _start_voice(self, *, push_to_talk: bool = False) -> None:
        if self._closing:
            return
        self.feedback.stop()
        self.feedback.haptic_click()
        self.manager.start_voice(push_to_talk=push_to_talk)

    def _configure_timer(self) -> None:
        self.responding_timer = QTimer(self)
        self.responding_timer.setSingleShot(True)
        self.responding_timer.timeout.connect(self._dismiss_response)

    def _build_menu(self, always_on_top: bool, wake_word_enabled: bool) -> None:
        self.context_menu = LumaContextMenu(
            self,
            always_on_top=always_on_top,
            wake_word_enabled=wake_word_enabled,
            microphone_name=self.manager.microphone_name,
        )
        self.context_menu.always_on_top_changed.connect(self._set_always_on_top)
        self.context_menu.wake_word_changed.connect(self._set_wake_word)
        self.context_menu.microphone_changed.connect(self._set_microphone)
        self.context_menu.quit_requested.connect(self._quit_luma)
        self.context_menu.show_result_requested.connect(self._show_last_result)
        self.context_menu.menu.addSeparator()
        self.context_menu.menu.addAction("Open Luma Panel…").triggered.connect(self._show_command_center)
        self.context_menu.menu.addAction("Screen Understanding…").triggered.connect(self._show_screen_understanding)
        if sys.platform == "win32":
            self.context_menu.menu.addSeparator()
            self.context_menu.menu.addAction("Model Setup…").triggered.connect(
                lambda: ModelSetupDialog(self).exec()
            )
            self.context_menu.menu.addAction("Setup and Indexed Folders…").triggered.connect(
                self._show_setup
            )
            self.context_menu.menu.addAction("Index Status…").triggered.connect(
                self._show_index_status
            )
        self.orb.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.orb.customContextMenuRequested.connect(self._show_context_menu)

    def _connect_manager(self) -> None:
        self.manager.files_ready.connect(self._choose_file)
        self.manager.tool_requested.connect(self._on_tool_requested)
        self.manager.file_opened.connect(self._remember_file_search)
        self.manager.selection_ready.connect(self._on_file_selection_voice)
        self.manager.wake_detected.connect(self._on_wake_detected)
        self.manager.wake_capture_ended.connect(self._on_wake_capture_ended)
        self.manager.listening_started.connect(self._on_listening_started)
        self.manager.answer_listening.connect(self._on_answer_listening)
        self.manager.answer_ended.connect(self._on_answer_ended)
        self.manager.processing_started.connect(self._on_processing_started)
        self.manager.transcript_ready.connect(self._on_transcript_ready)
        self.manager.progress.connect(self._on_voice_progress)
        self.manager.result_ready.connect(self._on_result_ready)
        self.manager.voice_cancelled.connect(self._on_voice_cancelled)
        self.manager.voice_error.connect(self._on_voice_error)
        self.manager.wake_word_error.connect(self._on_wake_word_error)
        self.manager.shutdown_finished.connect(self._on_shutdown_finished)

    def show_status(self, text: str) -> None:
        self.status_label.setToolTip(text)
        center = self._command_center
        if center is not None and center.isVisible():
            self.status_label.hide()
            center.show_status(text)
            return
        first_line = text.partition("\n")[0]
        self._style_floating_labels()
        self.status_label.setText(
            self.status_label.fontMetrics().elidedText(
                first_line, Qt.TextElideMode.ElideRight, WINDOW_WIDTH - 16
            )
        )
        self.status_label.show()

    def _style_floating_labels(self) -> None:
        """Status text beneath the orb shares the response's background-free, adaptive look."""
        options = system_display_options()
        dark = is_dark(str(self.window_settings.settings.value("command_center_theme", "System")))
        for label in (self.status_label, self.keep_awake_label):
            style_floating_text(label, dark=dark, high_contrast=options.high_contrast,
                                reduce_transparency=options.reduce_transparency)

    def hide_status(self) -> None:
        self.status_label.clear()
        self.status_label.setToolTip("")
        self.status_label.hide()
        if self._command_center is not None:
            self._command_center.show_status("")

    def _show_context_menu(self, position: QPoint) -> None:
        self.context_menu.show_at(self.orb, position)

    def _set_wake_word(self, enabled: bool) -> None:
        self.window_settings.save_wake_word(enabled)
        self.manager.set_wake_word_enabled(enabled)

    def _set_microphone(self, name: object) -> None:
        microphone = name if isinstance(name, str) and name else None
        self.window_settings.save_microphone(microphone)
        self.manager.set_microphone(microphone)

    def _set_always_on_top(self, enabled: bool) -> None:
        position = self.pos()
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, enabled)
        self.show()
        self.move(position)
        if enabled:
            self.raise_()
        self.window_settings.save_always_on_top(enabled)

    def _on_wake_detected(self) -> None:
        if self.manager.wake_cue_allowed():
            self.feedback.stop()
            self.feedback.play(Cue.WAKE, load_timeout=60)
        else:
            self.feedback.haptic(Cue.WAKE)
        self._finish_notch("voice", Status.WAKE)

    def _on_listening_started(self) -> None:
        self._file_recovery = None
        self._tool_requested_for_voice = False
        if self._file_dialog is not None:
            self._file_dialog.listen.setEnabled(False)
            self._file_dialog.status.setText("Listening for your selection…")
        self._dismiss_response()
        self.orb.set_state(OrbState.LISTENING)
        self._begin_notch("voice", Status.LISTENING)
        self.feedback.capture_active(True, keep_wake=self.manager.wake_cue_allowed())
        if self._command_center is not None and self._command_center.isVisible():
            self._command_center.show_status("Listening…")

    @Slot()
    def _on_answer_listening(self) -> None:
        # The island keeps showing the question; the orb shows that Luma is listening for the answer.
        self.orb.set_state(OrbState.LISTENING)
        self._begin_notch("voice", Status.LISTENING)
        self.feedback.capture_active(True)

    @Slot()
    def _on_answer_ended(self) -> None:
        self.feedback.capture_active(False)
        self._finish_notch("voice")
        if self.orb.state is OrbState.LISTENING:
            self.orb.set_state(OrbState.RESPONDING if self.reply.isVisible() else OrbState.IDLE)

    def _on_processing_started(self) -> None:
        self.feedback.capture_active(False)
        self.orb.set_state(OrbState.PROCESSING)
        self._web_offline.discard("voice")
        self._begin_notch("voice", Status.RECOGNIZING)
        self.show_status("Transcribing...")

    def _on_transcript_ready(self, _transcript: str) -> None:
        self.feedback.play(Cue.ACCEPTED)
        self._begin_notch("voice", Status.UNDERSTANDING)
        self.show_status("Processing command...")

    @Slot(str, int)
    def _on_voice_progress(self, stage: str, count: int) -> None:
        if self._closing:
            return
        if text := activity_text(stage, count):
            self.show_status(text)
        self._panel_activity("voice", stage, count)

    def _on_result_ready(self, result: str) -> None:
        from_voice = self.sender() is self.manager
        source = self.manager.result_citation if from_voice else None
        if not from_voice or result not in ("Adding the event to Calendar…", "Kalendereintrag wird erstellt…"):
            self._display_result(result, citation=source)
        offline = "voice" in self._web_offline
        self._web_offline.discard("voice")
        if offline:
            self._finish_notch("voice", Status.OFFLINE, only_active=True)
        else:
            card = self.manager.result_card if from_voice else None
            text = result if from_voice and self.manager.public_preview else ""
            self._finish_notch("voice", Status.RESULT if card else Status.READY, only_active=True, card=card, text=text)
        if not self._closing and monotonic() - self._asked_at > 2.0:
            self.feedback.play(Cue.RESPONSE)

    def _on_voice_cancelled(self) -> None:
        if self._closing:
            return
        self._return_to_idle()
        self._finish_notch("voice", Status.CANCELLED)
        self.feedback.play(Cue.CANCELLED)
        if self._file_dialog is not None:
            self._file_dialog.listen.setEnabled(True)
            self._file_dialog.status.setText("Voice cancelled.")
        elif self._command_center is not None and self._command_center.isVisible():
            self._command_center.show_status("Voice cancelled.")

    def _display_result(self, result: str, *, citation: Citation | None = None,
                        action: tuple[str, Callable[[], None]] | None = None) -> None:
        self._last_response = result
        self._last_citation = citation
        self.context_menu.set_result_available(True)
        self.orb.set_state(OrbState.RESPONDING)
        if self._tool_requested_for_voice:
            self._tool_requested_for_voice = False
            self.hide_status()
        else:
            self.hide_status()
            center = self._command_center
            if center is not None and center.isVisible():
                preview = display_number(result) or " ".join(result[:180].split())
                center.show_status(preview + ("…" if len(result) > 180 else ""), action=action)
            else:
                self.reply.present(
                    result, mode=str(self.window_settings.settings.value("command_center_theme", "System")),
                    high_contrast=system_display_options().high_contrast, recoverable=self._file_recovery is not None,
                    citation=citation, action=action,
                )
        self._restart_response_timer()

    def _on_voice_error(self, error: str) -> None:
        self.feedback.capture_active(False)
        self.feedback.play(Cue.ERROR)
        if self._file_dialog is not None:
            self._file_dialog.listen.setEnabled(True)
            self._file_dialog.status.setText(error)
            self._return_to_idle()
            self._finish_notch("voice", Status.ERROR)
            return
        self._display_result(error)
        self._finish_notch("voice", Status.ERROR)

    def _on_wake_word_error(self, error: str) -> None:
        self._display_result(error)
        self._finish_notch("voice", Status.ERROR)
        self.feedback.play(Cue.ERROR)

    @Slot()
    def _on_wake_capture_ended(self) -> None:
        self.feedback.capture_active(False)

    @Slot(object, str)
    def _notch_chat_result(self, card: ResultCard | None, text: str) -> None:
        if "chat" not in self._web_offline:
            self._finish_notch("chat", Status.READY, only_active=True, card=card, text=text)

    def _on_chat_completed(self, success: bool) -> None:
        offline = "chat" in self._web_offline
        self._web_offline.discard("chat")
        self._finish_notch(
            "chat", Status.OFFLINE if offline else Status.READY if success else Status.ERROR,
            only_active=success,
        )
        if not self._closing and (not success or monotonic() - self._asked_at > 2.0):
            self.feedback.play(Cue.RESPONSE if success else Cue.ERROR)

    def _on_task_completed(self, success: bool) -> None:
        if not self._closing:
            self.feedback.play(Cue.TASK if success else Cue.ERROR)

    def _show_reminder(self, message: str) -> None:
        if self._closing:
            return
        if self.orb.state in {OrbState.LISTENING, OrbState.PROCESSING}:
            QTimer.singleShot(1000, self, lambda: self._show_reminder(message))
        else:
            self._display_result(message)

    def _show_last_result(self) -> None:
        if self._last_response is None:
            return
        center = self._ensure_command_center()
        if center is None:
            self.show_status(self._last_response)
            return
        self.responding_timer.stop()
        self._return_to_idle()
        center.show_result(self._last_response, recoverable=self._file_recovery is not None, citation=self._last_citation)
        center.present()

    def _restart_response_timer(self):
        self.responding_timer.stop()
        if self.response_seconds:
            self.responding_timer.start(self.response_seconds * 1000)

    def _set_response_seconds(self, seconds):
        self.window_settings.save_response_seconds(seconds)
        self.response_seconds = seconds
        if self.orb.state is OrbState.RESPONDING:
            self._restart_response_timer()

    def _dismiss_response(self):
        self.responding_timer.stop()
        center = self._command_center
        if center is not None:
            center.chat.clear_orb_result()
        self.reply.hide()
        self.hide_status()
        if self.orb.state is OrbState.RESPONDING:
            self._return_to_idle()

    def _return_to_idle(self) -> None:
        self._finish_notch("voice")
        self.feedback.capture_active(False)
        self.orb.set_state(OrbState.IDLE)
        self.reply.hide()
        self.hide_status()

    def _stop_model_operations(self) -> bool:
        dialogs = [
            widget for widget in QApplication.allWidgets()
            if isinstance(widget, ModelSetupDialog) and widget.busy
        ]
        if not dialogs:
            return True
        answer = QMessageBox.question(
            self, "Model installation", "Stop the model download and quit Luma? You can install the model again later.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return False
        for dialog in dialogs:
            dialog.cancel_download()
        return True

    def _quit_luma(self) -> None:
        if self._closing or not self._stop_model_operations():
            return
        self._closing = True
        logging.getLogger(__name__).debug("Application quit requested")
        self._shutdown_deadline.start()
        self._shutdown_poll.start()
        self._close_notch()
        self._update_notice_timer.stop()
        self._power_tick.stop()
        self.updates.shutdown()
        clarifications.clear()
        if self._clarification_token:
            self._clear_clarification(self._clarification_token)
        if self._clarification_worker is not None:
            self._clarification_worker.requestInterruption()
        self._cancel_desktop_action()
        if self._organizer is not None:
            self._organizer.cancel()
        if self._agenda is not None:
            self._agenda.cancel()
        if self._power is not None:
            self._power.shutdown()
        if self._selection_shortcut is not None:
            self._selection_shortcut.close()
            self._selection_shortcut = None
        if self._panel_shortcut is not None:
            self._panel_shortcut.close()
            self._panel_shortcut = None
        self._cancel_selection()
        self.automations.shutdown()
        if self._command_center is not None:
            self._command_center.cancel_jobs()
            self._command_center.setEnabled(False)
            self._command_center.hide()
        for widget in QApplication.allWidgets():
            if isinstance(widget, (SetupDialog, ModelSetupDialog, FileSelectionDialog)):
                widget.reject()
        self._dismiss_response()
        if self._index_dialog is not None:
            self._index_dialog.close()
        self.index_manager.shutdown()
        self.manager.request_shutdown()
        self.feedback.begin_shutdown()
        self._finish_shutdown_if_ready()

    def _on_shutdown_finished(self) -> None:
        self._shutdown_complete = True
        self._on_center_job_finished()

    def _on_center_job_finished(self) -> None:
        if self._closing:
            # Let the finishing thread return from run() before checking it.
            QTimer.singleShot(0, self, self._finish_shutdown_if_ready)

    def shutdown_pending(self) -> list[str]:
        """Name the work that still prevents an orderly exit."""
        pending = []
        for busy, name in (
            (not self._shutdown_complete, "voice input"), (not self._index_stopped, "file indexing"),
            (self.file_worker is not None, "opening a file"), (self.automations.busy, "scheduled workflow"),
            (self._selection_worker is not None or self._selection_answer is not None, "selected text"), (self._desktop_worker is not None, "desktop action"),
            (self.feedback.shutting_down, "shutdown sound"),
            (self.updates.worker is not None, "checking or downloading an update"),
            (self._clarification_worker is not None, "clarification reply"),
            (self._command_center is not None and self._command_center.busy, "panel task"),
        ):
            if busy:
                pending.append(name)
        # Destroying a running QThread aborts the process, including threads no flag tracks.
        pending.extend(type(thread).__name__ for thread in self.findChildren(QThread) if thread.isRunning())
        return list(dict.fromkeys(pending))

    def _finish_shutdown_if_ready(self) -> None:
        if self._closing and not self.shutdown_pending():
            self._shutdown_poll.stop()
            self._shutdown_deadline.stop()
            self.close()

    def _persist_state(self) -> None:
        self.window_settings.settings.sync()
        application_settings().sync()

    def _shutdown_timed_out(self) -> None:
        center = self._command_center
        if center and (center.storage.operation == "cleanup"
                       or (center.maintenance is not None and center.maintenance.activity is not None)):
            # Never force an exit between a staged rename and its Trash handoff or rollback.
            self._shutdown_deadline.start()
            return
        pending = self.shutdown_pending()
        if not pending:
            self._finish_shutdown_if_ready()
            return
        logging.getLogger(__name__).warning(
            "Quitting after %.0f seconds; still stopping: %s", SHUTDOWN_GRACE_MS / 1000, ", ".join(pending),
        )
        if self._exit_process is None:
            return
        self._shutdown_poll.stop()
        self._persist_state()
        self._exit_process(0)

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._closing and not self.shutdown_pending():
            self._persist_state()
            if self._command_center is not None:
                self._command_center.close()
            event.accept()
            return
        event.ignore()
        QTimer.singleShot(0, self._quit_luma)

    def moveEvent(self, event: QMoveEvent) -> None:
        self.window_settings.save_position(self.pos())
        super().moveEvent(event)
        if self._command_center is not None and self._command_center.isVisible():
            self._command_center.reposition()
        if hasattr(self, "reply") and self.reply.isVisible():
            self.reply.reposition()


def main() -> None:
    app = QApplication(sys.argv)
    install_typography(app)
    app.setApplicationName(APPLICATION_NAME)
    app.setApplicationVersion("0.1.1")
    icon_path = resource_path("assets", "luma_icon.png")
    app.setWindowIcon(QIcon(str(icon_path)))
    window = LumaWindow(exit_process=exit_process)
    window.show()
    window.raise_()
    window.activateWindow()
    window.setFocus()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
