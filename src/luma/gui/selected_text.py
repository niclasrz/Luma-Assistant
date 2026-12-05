"""Transient selected-text controls inside the existing Assistant panel."""

from __future__ import annotations

import sys

from PySide6.QtCore import QSettings, Qt, QThread, QTimer, Signal, Slot
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from luma.ai.backend import ChatMessage, LocalRuntimeUnavailableError
from luma.ai.context import ContextLimitError
from luma.selection import (
    SHORTCUT_KEY,
    Capture,
    CaptureError,
    Status,
    capture_selection,
)
from luma.selection.actions import Action, Language, answer_selection, messages_for
from luma.selection.shortcut import KEYS

APPROVALS_KEY = "selection/approved_apps"

_STATUS_TEXT = {
    Status.EMPTY: "No text selected. Select a passage and try again, or paste it here.",
    Status.UNSUPPORTED: "This app or control does not expose a supported selection. You can paste text here.",
    Status.PROTECTED: "Luma cannot read this protected field or app.",
    Status.PERMISSION: "Selection access is unavailable. You can paste text here.",
    Status.STALE: "The source changed. Select the text again and retry.",
    Status.TOO_LONG: "Select or paste a shorter passage, up to 4,000 UTF-16 units.",
    Status.MULTIPLE: "Select one continuous passage and try again.",
    Status.UNAVAILABLE: "Luma could not read this selection. You can paste the passage here.",
}


def approved_apps(settings: QSettings) -> set[str]:
    saved = settings.value(APPROVALS_KEY, [], type=list)
    return {value for value in saved if isinstance(value, str)} if isinstance(saved, list) else set()


class CaptureWorker(QThread):
    completed = Signal(object)

    def __init__(self, approved: set[str], parent: QWidget) -> None:
        super().__init__(parent)
        self.approved = approved

    def run(self) -> None:
        try:
            result = capture_selection(self.approved, self.isInterruptionRequested)
        except InterruptedError:
            return
        except (AttributeError, RuntimeError, TypeError, ValueError, OSError):
            result = Capture(Status.UNAVAILABLE)
        if not self.isInterruptionRequested():
            self.completed.emit(result)


class SelectionWorker(QThread):
    completed = Signal(str, str)

    def __init__(self, messages: list[ChatMessage], parent: QWidget) -> None:
        super().__init__(parent)
        self.messages = messages

    def run(self) -> None:
        answer, error = "", ""
        try:
            answer = answer_selection(self.messages, self.isInterruptionRequested)
        except InterruptedError:
            return
        except ContextLimitError:
            error = "The passage is too long for this model. Try a shorter selection."
        except (FileNotFoundError, LocalRuntimeUnavailableError):
            error = "Open Model Setup to install or configure an on-device model."
        except (OSError, RuntimeError, TypeError, ValueError):
            error = "The on-device model could not complete this action."
        finally:
            self.messages.clear()
        if not self.isInterruptionRequested():
            self.completed.emit(answer, error)


class SelectedTextPanel(QWidget):
    back_requested = Signal()
    shortcut_requested = Signal(str)
    job_finished = Signal()
    activity = Signal(str, int)

    def __init__(self, settings: QSettings, parent: QWidget) -> None:
        super().__init__(parent)
        self.settings = settings
        self.worker: SelectionWorker | None = None
        self._capture = Capture(Status.UNAVAILABLE)
        self._expiry = QTimer(self, singleShot=True, interval=120_000)
        self._expiry.timeout.connect(self._expire)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        header = QHBoxLayout()
        title = QLabel("Selected text")
        title.setObjectName("sectionHeading")
        header.addWidget(title)
        header.addStretch()
        back = QPushButton("Back to chat")
        back.clicked.connect(self.back_requested.emit)
        header.addWidget(back)
        layout.addLayout(header)

        shortcut_row = QHBoxLayout()
        self.shortcut_enabled = QCheckBox("Global shortcut")
        self.shortcut_enabled.toggled.connect(self._shortcut_changed)
        self.shortcut = QComboBox()
        self.shortcut.setAccessibleName("Selection shortcut")
        prefix = "⌘⇧" if sys.platform == "darwin" else "Ctrl+Shift+"
        for key in KEYS:
            self.shortcut.addItem(prefix + key, key)
        self.shortcut.setCurrentIndex(max(0, self.shortcut.findData(settings.value(SHORTCUT_KEY, ""))))
        shortcut_row.addWidget(self.shortcut_enabled)
        shortcut_row.addWidget(self.shortcut)
        shortcut_row.addStretch()
        self.forget = QPushButton("Forget approved apps")
        self.forget.clicked.connect(self._forget)
        shortcut_row.addWidget(self.forget)
        layout.addLayout(shortcut_row)

        self.status = QLabel(wordWrap=True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setAccessibleName("Selection status")
        layout.addWidget(self.status)
        self.approve = QPushButton()
        self.approve.clicked.connect(self._approve)
        layout.addWidget(self.approve)
        self.permission = QPushButton("Open Accessibility permission")
        self.permission.clicked.connect(self._request_permission)
        layout.addWidget(self.permission)

        self.passage = QPlainTextEdit()
        self.passage.setUndoRedoEnabled(False)
        self.passage.setAccessibleName("Selected passage")
        self.passage.setPlaceholderText("Paste a passage here")
        self.passage.setMinimumHeight(52)
        layout.addWidget(self.passage, 1)

        controls = QHBoxLayout()
        self.action = QComboBox()
        self.action.setAccessibleName("Selected text action")
        for action in Action:
            self.action.addItem(action.value, action.value)
        self.action.currentIndexChanged.connect(self._update_controls)
        controls.addWidget(self.action)
        self.language = QComboBox()
        self.language.setAccessibleName("Translation language")
        for language in Language:
            self.language.addItem(language.value, language.value)
        controls.addWidget(self.language)
        controls.addStretch()
        self.run_button = QPushButton("Run on-device")
        self.run_button.clicked.connect(self._run)
        controls.addWidget(self.run_button)
        layout.addLayout(controls)
        self.detail = QLineEdit()
        self.detail.setMaxLength(400)
        self.detail.returnPressed.connect(self._run)
        layout.addWidget(self.detail)

        self.result = QPlainTextEdit()
        self.result.setUndoRedoEnabled(False)
        self.result.setReadOnly(True)
        self.result.setAccessibleName("Selected text result")
        self.result.setMinimumHeight(48)
        layout.addWidget(self.result, 1)
        self.copy = QPushButton("Copy result")
        self.copy.clicked.connect(self._copy)
        layout.addWidget(self.copy, alignment=Qt.AlignmentFlag.AlignLeft)
        self.show_capture(None)

    @property
    def busy(self) -> bool:
        return self.worker is not None

    def set_shortcut_active(self, key: str) -> None:
        prior = self.shortcut_enabled.blockSignals(True)
        self.shortcut_enabled.setChecked(bool(key))
        self.shortcut_enabled.blockSignals(prior)
        self.shortcut.setEnabled(not key)
        if key:
            self.shortcut.setCurrentIndex(self.shortcut.findData(key))

    def _shortcut_changed(self, enabled: bool) -> None:
        self.shortcut_requested.emit(self.shortcut.currentData() if enabled else "")

    def show_capture(self, capture: Capture | None) -> None:
        self.clear()
        self._capture = capture or Capture(Status.UNAVAILABLE)
        status = self._capture.status
        source = self._capture.source
        self.approve.setVisible(status is Status.APP_APPROVAL and source is not None)
        if status is Status.APP_APPROVAL and source is not None:
            self.approve.setText(f"Allow selection from {source.name}")
            self.status.setText("Approve this app, then return to it and use the shortcut again.")
        elif status is Status.OK and source is not None:
            self.status.setText(f"Selection from {source.name}.")
        elif capture is None:
            self.status.setText("Use the global shortcut in a supported app, or paste a passage.")
        else:
            self.status.setText(_STATUS_TEXT[status])
        self.permission.setVisible(status is Status.PERMISSION and sys.platform == "darwin")
        allow_input = status not in (Status.PROTECTED, Status.APP_APPROVAL)
        self.passage.setVisible(allow_input)
        self.passage.setReadOnly(status is Status.OK)
        self.passage.setPlainText(self._capture.text)
        self.action.setVisible(allow_input)
        self.run_button.setVisible(allow_input)
        self.forget.setEnabled(bool(approved_apps(self.settings)))
        self._update_controls()
        self._expiry.start()

    def prepare_summary(self) -> None:
        self.action.setCurrentIndex(self.action.findData(Action.SUMMARIZE.value))
        if self._capture.status is Status.OK:
            self._run()
        elif self._capture.status is Status.UNAVAILABLE:
            self.status.setText("Return to the source and use the selected-text shortcut, or paste the paragraph here.")

    def focus_input(self) -> None:
        for widget in (self.approve, self.permission, self.action if self.passage.isReadOnly() else self.passage):
            if not widget.isHidden():
                widget.setFocus(Qt.FocusReason.ShortcutFocusReason)
                return
        self.shortcut_enabled.setFocus(Qt.FocusReason.ShortcutFocusReason)

    def _approve(self) -> None:
        if self._capture.status is not Status.APP_APPROVAL or self._capture.source is None:
            return
        approved = approved_apps(self.settings) | {self._capture.source.identifier}
        self.settings.setValue(APPROVALS_KEY, sorted(approved))
        self.show_capture(None)
        self.status.setText("App approved. Return to the source, select text, and use the shortcut again.")

    def _forget(self) -> None:
        self.settings.remove(APPROVALS_KEY)
        self.show_capture(None)
        self.status.setText("Selection app approvals cleared.")

    def _request_permission(self) -> None:
        if sys.platform != "darwin":
            return
        from luma.selection.macos import request_accessibility

        try:
            request_accessibility()
        except (ImportError, OSError):
            pass
        self.status.setText("Allow Luma in Accessibility settings, then select text and try the shortcut again.")

    def _update_controls(self) -> None:
        action = Action(self.action.currentData())
        allowed = not self.action.isHidden()
        self.language.setVisible(allowed and action is Action.TRANSLATE)
        self.detail.setVisible(allowed and action in (Action.ASK, Action.REWRITE))
        placeholder = "Question about the selection" if action is Action.ASK else "Rewrite preference (optional)"
        self.detail.setAccessibleName(placeholder)
        self.detail.setPlaceholderText(placeholder)
        self.run_button.setEnabled(allowed and not self.busy)

    def _run(self) -> None:
        if self.busy or self.run_button.isHidden():
            return
        try:
            messages = messages_for(
                Action(self.action.currentData()), self.passage.toPlainText(),
                language=Language(self.language.currentData()), detail=self.detail.text(),
            )
        except CaptureError as error:
            self.status.setText(_STATUS_TEXT[error.status])
            return
        except ValueError as error:
            self.status.setText(str(error))
            return
        self.result.clear()
        self.result.hide()
        self.copy.hide()
        self._expiry.start()
        self.status.setText("Working on-device…")
        self.activity.emit("selected-text", 0)
        worker = SelectionWorker(messages, self)
        self.worker = worker
        self._update_controls()
        worker.completed.connect(self._completed)
        worker.finished.connect(self._finished)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    @Slot(str, str)
    def _completed(self, answer: str, error: str) -> None:
        if self.worker is None or self.worker.isInterruptionRequested() or not self.isVisible():
            return
        self.status.setText(error or "On-device result.")
        self.activity.emit("error" if error else "done", 0)
        if answer:
            self.result.setPlainText(answer)
            self.result.show()
            self.copy.show()
            self._expiry.start()

    @Slot()
    def _finished(self) -> None:
        self.worker = None
        self._update_controls()
        self.job_finished.emit()

    def _copy(self) -> None:
        if not self.copy.isHidden():
            QApplication.clipboard().setText(self.result.toPlainText())
            self.status.setText("Result copied. Paste it yourself if you want to edit the source.")

    def _expire(self) -> None:
        self.show_capture(None)
        self.status.setText("Selection cleared. Capture or paste a new passage.")

    def clear(self) -> None:
        self._expiry.stop()
        self._capture = Capture(Status.UNAVAILABLE)
        if self.worker is not None:
            self.worker.requestInterruption()
        self.passage.clear()
        self.detail.clear()
        self.result.clear()
        self.result.hide()
        self.copy.hide()
