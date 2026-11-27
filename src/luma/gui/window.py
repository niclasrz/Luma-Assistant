"""The Luma window: widgets, menus, and status presentation."""

from __future__ import annotations

import logging
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QPoint, Qt, QTimer, Signal, Slot
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QCloseEvent,
    QFont,
    QIcon,
    QKeySequence,
    QMoveEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QDialogButtonBox,
    QLabel,
    QMainWindow,
    QMenuBar,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)

from luma.gui.automations import AutomationManager
from luma.gui.context_menu import LumaContextMenu
from luma.gui.display_options import system_display_options
from luma.gui.feedback import Cue, InteractionFeedback
from luma.gui.file_selection import FileSelectionDialog
from luma.gui.index_manager import IndexManager
from luma.gui.model_setup import ModelSetupDialog
from luma.gui.orb import OrbState, OrbWidget
from luma.gui.orb_reply import OrbReply, display_number
from luma.gui.response_view import ResponseDialog
from luma.gui.setup import SetupDialog
from luma.gui.typography import install_typography
from luma.gui.voice_worker import FileOpenWorker
from luma.gui.window_settings import RESPONSE_DURATIONS, WindowSettings
from luma.gui.worker_manager import WorkerManager
from luma.knowledge import Citation
from luma.paths import APPLICATION_NAME, database_path, resource_path
from luma.search.catalog import configured
from luma.search.matcher import FileSearch
from luma.selection import SHORTCUT_KEY

if TYPE_CHECKING:
    from luma.diagnostics.power import KeepAwake
    from luma.gui.command_center import CommandCenter
    from luma.gui.desktop_job import DesktopJob
    from luma.gui.selected_text import CaptureWorker
    from luma.selection import Capture
    from luma.selection.shortcut import Shortcut
    from luma.window_management import WindowManager

WINDOW_WIDTH = 240
WINDOW_HEIGHT = 125


class LumaWindow(QMainWindow):
    """GUI shell; WorkerManager owns the microphone and worker lifecycle."""

    selection_invoked = Signal()
    keep_awake_changed = Signal(object, str)

    def __init__(self) -> None:
        super().__init__()
        self._closing = False
        self._shutdown_complete = False
        self._last_response: str | None = None
        self._last_citation: Citation | None = None
        self._index_dialog: ResponseDialog | None = None
        self._command_center: CommandCenter | None = None
        self._tool_requested_for_voice = False
        self._selection_worker: CaptureWorker | None = None
        self._desktop_worker: DesktopJob | None = None
        self._desktop_report = False
        self._power: KeepAwake | None = None
        self._windows: WindowManager | None = None
        self._selection_shortcut: Shortcut | None = None
        self._selection_key = ""
        self._selection_shortcut_failed = False
        self.selection_invoked.connect(self._capture_selected_text, Qt.ConnectionType.QueuedConnection)
        # Publish GUI-thread requests immediately and queue timer-thread notifications.
        self.keep_awake_changed.connect(self._power_status)
        application = QApplication.instance()
        if isinstance(application, QApplication):
            application.applicationStateChanged.connect(self._check_power_deadline)

        self.file_worker: FileOpenWorker | None = None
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
        self.feedback = InteractionFeedback(self.window_settings.settings, self)
        self.feedback.shutdown_finished.connect(self._on_center_job_finished)
        self.automations.task_completed.connect(self._on_task_completed)
        self.automations.reminder.connect(self._show_reminder)
        preferences = self.window_settings.load()
        self.response_seconds = preferences.response_seconds
        self.manager = WorkerManager(
            microphone_name=preferences.microphone_name,
            wake_word_enabled=preferences.wake_word_enabled,
            parent=self,
        )

        self._configure_window(preferences.always_on_top)
        self._build_ui()
        self._configure_timer()
        self._build_menu(preferences.always_on_top, preferences.wake_word_enabled)
        self._connect_manager()
        self._build_application_menu()
        saved_shortcut = self.window_settings.settings.value(SHORTCUT_KEY, "", type=str)
        if isinstance(saved_shortcut, str) and saved_shortcut:
            self._set_selection_shortcut(saved_shortcut)
        # Reconcile device selection if startup detects a disconnected microphone.
        if self.context_menu.microphone_name != self.manager.microphone_name:
            self._set_microphone(self.context_menu.microphone_name)
        self.window_settings.restore_position(self)
        QTimer.singleShot(0, self._start_services)

    def _build_application_menu(self) -> None:
        self.application_menu = QMenuBar()
        self.application_menu.setNativeMenuBar(True)
        menu = self.application_menu.addMenu("Luma")
        about = menu.addAction("About Luma")
        about.setMenuRole(QAction.MenuRole.AboutRole)
        about.triggered.connect(
            lambda: QMessageBox.about(self, "About Luma", "Luma Assistant 0.1.0 (development)\nLocal voice-controlled desktop assistant")
        )
        command_center = menu.addAction("Open Luma Panel…")
        command_center.setShortcut(QKeySequence("Ctrl+Shift+Space"))
        command_center.setShortcutContext(Qt.ShortcutContext.ApplicationShortcut)
        command_center.triggered.connect(self._show_command_center)
        self.addAction(command_center)
        menu.addAction("Selected Text…").triggered.connect(lambda: self._show_selected_text())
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

    def _ensure_command_center(self) -> CommandCenter | None:
        if self._closing:
            return None
        if self._command_center is None:
            from luma.gui.command_center import CommandCenter

            try:
                self._command_center = CommandCenter(
                    self, anchor=self.orb, automations=self.automations, configure_folders=self._show_setup,
                    feedback=self.feedback,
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
            self._command_center.chat.response_completed.connect(self._on_chat_completed)
            for panel in (self._command_center.converter, self._command_center.pdf_converter, self._command_center.media):
                panel.task_completed.connect(self._on_task_completed)
            self._command_center.dismissed.connect(self._dismiss_response)
            self._command_center.recover_file.connect(self._recover_file)
            self._command_center.selection_shortcut_requested.connect(self._set_selection_shortcut)
        return self._command_center

    @Slot(str)
    def _set_selection_shortcut(self, key: str) -> None:
        if self._selection_worker is not None:
            self._selection_worker.requestInterruption()
        if self._selection_shortcut is not None:
            self._selection_shortcut.close()
            self._selection_shortcut = None
        self._selection_key = ""
        self._selection_shortcut_failed = False
        if key and not self._closing:
            from luma.selection.shortcut import register

            try:
                self._selection_shortcut = register(key, self.selection_invoked.emit)
                self._selection_key = key
            except (OSError, ValueError, ImportError):
                self._selection_shortcut_failed = True
        self.window_settings.settings.setValue(SHORTCUT_KEY, self._selection_key)
        panel = self._command_center.selected_text if self._command_center is not None else None
        if panel is not None:
            panel.set_shortcut_active(self._selection_key)
            if self._selection_shortcut_failed:
                panel.status.setText("The shortcut is unavailable. Choose another chord, or paste a passage.")

    @Slot()
    def _capture_selected_text(self) -> None:
        if self._closing or self._selection_worker is not None or not self._selection_key:
            return
        from luma.gui.selected_text import CaptureWorker, approved_apps

        worker = CaptureWorker(approved_apps(self.window_settings.settings), self)
        self._selection_worker = worker
        worker.completed.connect(self._selection_captured)
        worker.finished.connect(self._selection_finished)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    @Slot(object)
    def _selection_captured(self, capture: Capture) -> None:
        if self._selection_worker is not None and not self._selection_worker.isInterruptionRequested():
            self._show_selected_text(capture)

    @Slot()
    def _selection_finished(self) -> None:
        self._selection_worker = None
        self._on_center_job_finished()

    def _show_selected_text(self, capture: Capture | None = None) -> None:
        if capture is None and self._selection_worker is not None:
            self._selection_worker.requestInterruption()
        center = self._ensure_command_center()
        if center is not None:
            self.reply.hide()
            center.show_selected_text(capture, self._selection_key)
            if self._selection_shortcut_failed and center.selected_text is not None:
                center.selected_text.status.setText("The shortcut is unavailable. Choose another chord, or paste a passage.")

    def _on_tool_requested(self, tool: str) -> None:
        if tool.startswith(("window:", "diagnostics:")):
            self._start_desktop_action(tool)
            return
        if (tool in ("converter", "calendar", "calendar-tomorrow")
                or tool.startswith(("clipboard-", "screen-", "maintenance-"))) and not self._closing:
            center = self._ensure_command_center()
            if center is not None:
                self.reply.hide()
                self._tool_requested_for_voice = True
                center.open_tool(tool)
                center.present(activate=False)

    @Slot(str)
    def _start_desktop_action(self, tool: str) -> None:
        from luma.gui.desktop_job import DesktopJob

        if self._closing:
            return
        diagnostic = tool.startswith("diagnostics:")
        if diagnostic:
            from luma.diagnostics import parse as parse_diagnostic

            measurement = parse_diagnostic(tool.removeprefix("diagnostics:"))
            if measurement is None:
                self._display_result("That system action is unavailable.")
                return
            if measurement.kind in {"keep", "stop"}:
                self._request_power(measurement.kind == "keep", measurement.seconds)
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
            return
        self._desktop_report = diagnostic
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

    def _request_power(self, start: bool, duration: int | None) -> None:
        from luma.diagnostics.power import KeepAwake, PowerError

        try:
            if start:
                if duration is None:
                    raise PowerError("Specify a duration from 1 minute to 24 hours, such as “two hours”.")
                if self._power is None:
                    self._power = KeepAwake(self.keep_awake_changed.emit)
                deadline = self._power.start(duration)
                end = datetime.fromtimestamp(deadline).strftime("%H:%M")
                message = f"Keep Awake requested until {end}. The display can still sleep."
                if sys.platform == "win32":
                    message += " Windows power policy can end the request sooner."
            else:
                message = ("Keep Awake stopped." if self._power is not None and self._power.stop()
                           else "Keep Awake is inactive.")
        except PowerError as error:
            if self._power is not None:
                self._power_status(self._power.deadline, "")
            self._display_result(str(error))
            self.feedback.play(Cue.ERROR)
        else:
            self._display_result(message)
            self.feedback.play(Cue.TASK)

    @Slot(object, str)
    def _power_status(self, deadline: float | None, message: str) -> None:
        if self._closing or (self._power is not None and self._power.deadline != deadline):
            return
        if deadline is None:
            self.keep_awake_label.hide()
        else:
            text = "Keep Awake · " + datetime.fromtimestamp(deadline).strftime("%H:%M")
            self.keep_awake_label.setText(text)
            self.keep_awake_label.show()
        if message:
            self._display_result(message)
            self.feedback.play(Cue.TASK if deadline is None else Cue.ERROR)

    @Slot(Qt.ApplicationState)
    def _check_power_deadline(self, state: Qt.ApplicationState) -> None:
        if state == Qt.ApplicationState.ApplicationActive and self._power is not None:
            self._power.stop_if_expired()

    @Slot()
    def _cancel_desktop_action(self) -> None:
        if self._desktop_worker is not None:
            self._desktop_worker.requestInterruption()

    @Slot()
    def _desktop_finished(self) -> None:
        self._desktop_worker = None
        self._on_center_job_finished()

    def _show_screen_understanding(self) -> None:
        if not self._closing and (center := self._ensure_command_center()) is not None:
            self.reply.hide()
            center.show_screen("extract")

    def _start_services(self):
        if self._closing:
            return
        self.feedback.play(Cue.STARTUP)
        if not configured(self.index_manager.db_path):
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
        if self._closing:
            self.close()

    def _on_index_stopped(self):
        self._index_stopped = True
        if self._shutdown_complete:
            QTimer.singleShot(0, self.close)

    def _configure_window(self, always_on_top: bool) -> None:
        self.setWindowTitle("Luma Assistant")
        self.setFixedSize(WINDOW_WIDTH, WINDOW_HEIGHT)
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint)
        self.setWindowFlag(Qt.WindowType.NoDropShadowWindowHint)
        if always_on_top:
            self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setStyleSheet("background: transparent;")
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
        self.status_label.setStyleSheet(
            "QLabel { color: rgba(248, 250, 255, 245); background: transparent; }"
        )
        self.status_label.hide()
        layout.addWidget(self.status_label, alignment=Qt.AlignmentFlag.AlignCenter)
        self.keep_awake_label = QLabel()
        tag_font = QFont(font)
        tag_font.setPointSizeF(9.0)
        self.keep_awake_label.setFont(tag_font)
        self.keep_awake_label.setTextFormat(Qt.TextFormat.PlainText)
        self.keep_awake_label.setAccessibleName("Keep Awake status")
        self.keep_awake_label.setStyleSheet(self.status_label.styleSheet())
        self.keep_awake_label.setToolTip("Luma's temporary idle-sleep request. The display can still sleep.")
        self.keep_awake_label.hide()
        layout.addWidget(self.keep_awake_label, alignment=Qt.AlignmentFlag.AlignCenter)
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
        self.context_menu.menu.addAction("Selected Text…").triggered.connect(lambda: self._show_selected_text())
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
        self.manager.listening_started.connect(self._on_listening_started)
        self.manager.processing_started.connect(self._on_processing_started)
        self.manager.transcript_ready.connect(self._on_transcript_ready)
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
        self.status_label.setText(
            self.status_label.fontMetrics().elidedText(
                first_line, Qt.TextElideMode.ElideRight, WINDOW_WIDTH - 16
            )
        )
        self.status_label.show()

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
        self.feedback.stop()
        self.feedback.play(Cue.WAKE)

    def _on_listening_started(self) -> None:
        self._file_recovery = None
        self._tool_requested_for_voice = False
        if self._file_dialog is not None:
            self._file_dialog.listen.setEnabled(False)
            self._file_dialog.status.setText("Listening for your selection…")
        self._dismiss_response()
        self.orb.set_state(OrbState.LISTENING)
        self.feedback.capture_active(True)
        self.feedback.play(Cue.LISTENING)
        if self._command_center is not None and self._command_center.isVisible():
            self._command_center.show_status("Listening…")

    def _on_processing_started(self) -> None:
        self.feedback.capture_active(False)
        self.orb.set_state(OrbState.PROCESSING)
        self.show_status("Transcribing...")

    def _on_transcript_ready(self, _transcript: str) -> None:
        self.show_status("Processing command...")

    def _on_result_ready(self, result: str) -> None:
        source = self.manager.result_citation if self.sender() is self.manager else None
        self._display_result(result, citation=source)
        if not self._closing:
            self.feedback.play(Cue.RESPONSE)

    def _on_voice_cancelled(self) -> None:
        if self._closing:
            return
        self._return_to_idle()
        if self._file_dialog is not None:
            self._file_dialog.listen.setEnabled(True)
            self._file_dialog.status.setText("Voice cancelled.")
        elif self._command_center is not None and self._command_center.isVisible():
            self._command_center.show_status("Voice cancelled.")

    def _display_result(self, result: str, *, citation: Citation | None = None) -> None:
        self.feedback.capture_active(False)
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
                center.show_status(preview + ("…" if len(result) > 180 else ""))
            else:
                self.reply.present(
                    result, mode=str(self.window_settings.settings.value("command_center_theme", "System")),
                    high_contrast=system_display_options().high_contrast, recoverable=self._file_recovery is not None,
                    citation=citation,
                )
        self._restart_response_timer()

    def _on_voice_error(self, error: str) -> None:
        self.feedback.capture_active(False)
        self.feedback.play(Cue.ERROR)
        if self._file_dialog is not None:
            self._file_dialog.listen.setEnabled(True)
            self._file_dialog.status.setText(error)
            self._return_to_idle()
            return
        self._display_result(error)

    def _on_wake_word_error(self, error: str) -> None:
        self._display_result(error)
        self.feedback.play(Cue.ERROR)

    def _on_chat_completed(self, success: bool) -> None:
        if not self._closing:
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
        self.feedback.capture_active(False)
        self.orb.set_state(OrbState.IDLE)
        self.reply.hide()
        self.hide_status()

    def _quit_luma(self) -> None:
        if self._closing:
            return
        for widget in QApplication.allWidgets():
            if isinstance(widget, ModelSetupDialog) and widget.worker is not None:
                QMessageBox.information(self, "Model installation", "Wait for the model download to finish before quitting.")
                return
        self._closing = True
        self._cancel_desktop_action()
        if self._power is not None:
            self._power.shutdown()
        if self._selection_shortcut is not None:
            self._selection_shortcut.close()
            self._selection_shortcut = None
        if self._selection_worker is not None:
            self._selection_worker.requestInterruption()
        self.automations.shutdown()
        if self._command_center is not None:
            self._command_center.cancel_jobs()
            self._command_center.setEnabled(False)
        for widget in QApplication.allWidgets():
            if isinstance(widget, (SetupDialog, ModelSetupDialog, FileSelectionDialog)):
                widget.reject()
        self._dismiss_response()
        if self._index_dialog is not None:
            self._index_dialog.close()
        self.index_manager.shutdown()
        self.manager.request_shutdown()
        self.feedback.begin_shutdown()

    def _on_shutdown_finished(self) -> None:
        self._shutdown_complete = True
        if self._index_stopped:
            QTimer.singleShot(0, self.close)

    def _on_center_job_finished(self) -> None:
        if self._closing:
            QTimer.singleShot(0, self.close)

    def closeEvent(self, event: QCloseEvent) -> None:
        if (self._shutdown_complete and self._index_stopped and self.file_worker is None and not self.automations.busy
                and self._selection_worker is None
                and self._desktop_worker is None
                and not self.feedback.shutting_down
                and (self._command_center is None or not self._command_center.busy)):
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
    app.setApplicationVersion("0.1.0")
    icon_path = resource_path("assets", "luma_icon.png")
    app.setWindowIcon(QIcon(str(icon_path)))
    window = LumaWindow()
    window.show()
    window.raise_()
    window.activateWindow()
    window.setFocus()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
