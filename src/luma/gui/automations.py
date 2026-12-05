"""Local schedule execution and approval controls."""

import sqlite3
import time
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QDateTime, QObject, Qt, QThread, QTimer, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDateTimeEdit,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from luma.automations import (
    CADENCES,
    AutomationError,
    AutomationStore,
    Step,
    Workflow,
    automation_path,
    execute,
)
from luma.core.command import Intent
from luma.paths import database_path

_STEP_LABELS = {Intent.CALCULATE: "Calculate", Intent.SEARCH_FILES: "Search indexed files", Intent.REMINDER: "Reminder"}
_SCHEDULE_LABELS = ("Once", "Hourly", "Every 24 hours", "Every seven days")


class AutomationWorker(QThread):
    status = Signal(str)
    completed = Signal(bool)
    reminder = Signal(str)

    def __init__(self, path: Path, index: Path, workflow_id: str | None, parent: QObject) -> None:
        super().__init__(parent)
        self.path, self.index, self.workflow_id = path, index, workflow_id

    def run(self) -> None:
        try:
            store = AutomationStore(self.path)
            if self.isInterruptionRequested():
                return
            run = store.claim(self.workflow_id)
            if run is None:
                if self.workflow_id is not None:
                    self.status.emit("The workflow is expired, revoked or still running.")
                return
            outcome = execute(store, run, self.index, self.isInterruptionRequested)
            self.status.emit(f"Run recorded for {run.workflow.name}.")
            if outcome == "completed":
                for step in run.workflow.steps:
                    if step.intent is Intent.REMINDER:
                        self.reminder.emit(f"Reminder: {step.target}")
            if outcome != "cancelled":
                self.completed.emit(outcome == "completed")
        except (ValueError, OSError, sqlite3.Error):
            self.status.emit("Could not run the workflow. Check its definition and local storage.")
            self.completed.emit(False)


class AutomationManager(QObject):
    status = Signal(str)
    finished = Signal()
    task_completed = Signal(bool)
    reminder = Signal(str)

    def __init__(self, parent: QObject | None = None, *, index: Path | None = None) -> None:
        super().__init__(parent)
        self.path = automation_path()
        self.index = index if index is not None else database_path()
        self.worker: AutomationWorker | None = None
        self.closing = False
        self.timer = QTimer(self)
        self.timer.setInterval(30_000)
        self.timer.timeout.connect(self._tick)

    @property
    def busy(self) -> bool:
        return self.worker is not None

    def start(self) -> None:
        if not self.closing:
            self.timer.start()
            self._tick()

    def _tick(self) -> None:
        if self.path.is_file():
            self.run()

    def run(self, workflow_id: str | None = None) -> None:
        if self.busy or self.closing:
            return
        worker = AutomationWorker(self.path, self.index, workflow_id, self)
        self.worker = worker
        worker.status.connect(self.status)
        worker.completed.connect(self.task_completed)
        worker.reminder.connect(self.reminder)
        worker.finished.connect(self._finished)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _finished(self) -> None:
        self.worker = None
        self.finished.emit()

    def cancel(self) -> None:
        if self.worker is not None:
            self.worker.requestInterruption()

    def shutdown(self) -> None:
        self.closing = True
        self.timer.stop()
        self.cancel()


class WorkflowEditor(QDialog):
    def __init__(self, current: Workflow | None, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("Approve workflow" if current else "New workflow")
        form = QFormLayout(self)
        self.name = QLineEdit(current.name if current else "")
        self.name.setMaxLength(80)
        form.addRow("&Name", self.name)
        self.steps: list[tuple[QComboBox, QLineEdit]] = []
        for index in range(3):
            step = current.steps[index] if current and index < len(current.steps) else None
            kind = QComboBox()
            kind.addItem("No step", None)
            for intent, label in _STEP_LABELS.items():
                kind.addItem(label, intent)
            kind.setCurrentIndex(kind.findData(step.intent) if step else int(index == 0))
            kind.setAccessibleName(f"Step {index + 1} action")
            value = QLineEdit(step.target if step else "")
            value.setPlaceholderText("Calculator expression or filename")
            value.setMaxLength(160)
            value.setAccessibleName(f"Step {index + 1} input")
            row = QHBoxLayout()
            row.addWidget(kind)
            row.addWidget(value, 1)
            form.addRow(f"Step {index + 1}", row)
            self.steps.append((kind, value))
        self.start = QDateTimeEdit(QDateTime.currentDateTime().addSecs(300))
        self.start.setCalendarPopup(True)
        self.start.setDisplayFormat("yyyy-MM-dd HH:mm")
        form.addRow("&First run", self.start)
        self.cadence = QComboBox()
        self.cadence.addItems(list(_SCHEDULE_LABELS))
        if current is not None:
            self.cadence.setCurrentIndex(CADENCES.index(current.interval))
        form.addRow("&Repeat", self.cadence)
        self.grant = QComboBox()
        for days in (1, 7, 30):
            self.grant.addItem(f"{days} days", days)
        form.addRow("Approval expires in", self.grant)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def chosen_steps(self) -> tuple[Step, ...]:
        return tuple(
            Step(intent, field.text().strip()) for combo, field in self.steps
            if isinstance(intent := combo.currentData(), Intent)
        )


class AutomationsPanel(QWidget):
    def __init__(self, manager: AutomationManager, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.manager = manager
        layout = QVBoxLayout(self)
        description = QLabel("Schedules run while Luma is open. Approve the exact local actions and an expiry for each workflow.")
        description.setWordWrap(True)
        layout.addWidget(description)
        self.workflows = QListWidget()
        self.workflows.setAccessibleName("Scheduled workflows")
        self.workflows.currentRowChanged.connect(self._show_history)
        layout.addWidget(self.workflows)
        row = QHBoxLayout()
        for name, handler in (
            ("New…", self._add), ("Edit / approve…", self._edit), ("Run now", self._run),
            ("Revoke", self._revoke), ("Delete…", self._delete), ("Cancel run", manager.cancel),
        ):
            button = QPushButton(name)
            button.clicked.connect(handler)
            row.addWidget(button)
        layout.addLayout(row)
        self.history = QPlainTextEdit()
        self.history.setReadOnly(True)
        self.history.setAccessibleName("Workflow execution history")
        layout.addWidget(self.history)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        manager.status.connect(self.status.setText)
        manager.finished.connect(self._refresh)
        self._refresh()

    def _selected(self) -> Workflow | None:
        item = self.workflows.currentItem()
        value = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        return value if isinstance(value, Workflow) else None

    def _refresh(self) -> None:
        selected = self._selected()
        try:
            workflows = AutomationStore(self.manager.path).workflows() if self.manager.path.is_file() else ()
        except (ValueError, OSError, sqlite3.Error):
            self.status.setText("Could not read saved workflows.")
            return
        self.workflows.blockSignals(True)
        self.workflows.clear()
        for workflow in workflows:
            deadline = datetime.fromtimestamp(workflow.expires).strftime("%Y-%m-%d %H:%M")
            if not workflow.grant:
                state = "Revoked"
            elif workflow.expires <= time.time():
                state = "Approval expired"
            elif workflow.next_run is None:
                state = f"No scheduled run · approved until {deadline}"
            else:
                next_run = datetime.fromtimestamp(workflow.next_run).strftime("%Y-%m-%d %H:%M")
                state = f"Next {next_run} · approved until {deadline}"
            item = QListWidgetItem(f"{workflow.name}  ·  {state}")
            item.setData(Qt.ItemDataRole.UserRole, workflow)
            self.workflows.addItem(item)
            if selected is not None and workflow.id == selected.id:
                self.workflows.setCurrentItem(item)
        self.workflows.blockSignals(False)
        self._show_history()

    def _show_history(self) -> None:
        workflow = self._selected()
        if workflow is None:
            self.history.clear()
            return
        try:
            records = AutomationStore(self.manager.path).history(workflow.id)
        except (OSError, sqlite3.Error):
            self.status.setText("Could not read workflow history.")
            return
        self.history.setPlainText("\n\n".join(
            f"{datetime.fromtimestamp(run.started):%Y-%m-%d %H:%M}  ·  {run.status}\n{run.detail}" for run in records
        ) or "No runs recorded.")

    def _approved(self, title: str, details: str) -> bool:
        modal = QMessageBox(self)
        modal.setWindowTitle(title)
        modal.setTextFormat(Qt.TextFormat.PlainText)
        modal.setText(details)
        modal.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        modal.setDefaultButton(QMessageBox.StandardButton.No)
        return modal.exec() == QMessageBox.StandardButton.Yes

    def _add(self) -> None:
        self._edit_workflow(None)

    def _edit(self) -> None:
        selected = self._selected()
        if selected is not None:
            self._edit_workflow(selected)

    def _edit_workflow(self, current: Workflow | None) -> None:
        editor = WorkflowEditor(current, self)
        if editor.exec() != QDialog.DialogCode.Accepted:
            return
        name = editor.name.text()
        steps = editor.chosen_steps()
        start = editor.start.dateTime().toSecsSinceEpoch()
        expiry = int(time.time()) + int(editor.grant.currentData()) * 86400
        actions = "\n".join(f"{index}. {_STEP_LABELS[step.intent]} — {step.target}" for index, step in enumerate(steps, 1))
        if not self._approved(
            "Approve this workflow?",
            f"{name}\n{actions}\n\nFirst run: {editor.start.text()}\nRepeat: {editor.cadence.currentText()}"
            f"\nApproval expires: {datetime.fromtimestamp(expiry):%Y-%m-%d %H:%M}",
        ):
            return
        try:
            AutomationStore(self.manager.path).approve(
                name, steps, start, CADENCES[editor.cadence.currentIndex()], expiry, approved=True,
                workflow_id=current.id if current is not None else None,
            )
            self._refresh()
            self.status.setText("Workflow approved and saved.")
        except AutomationError as error:
            self.status.setText(str(error))
        except (OSError, sqlite3.Error):
            self.status.setText("Could not save this workflow.")

    def _run(self) -> None:
        selected = self._selected()
        if selected is not None:
            if self.manager.busy:
                self.status.setText("Wait for the active run to finish.")
            else:
                self.manager.run(selected.id)

    def _revoke(self) -> None:
        self._remove(False)

    def _delete(self) -> None:
        self._remove(True)

    def _remove(self, delete: bool) -> None:
        selected = self._selected()
        if selected is None:
            return
        if delete and not self._approved("Delete workflow?", f"Delete {selected.name} and its local execution history?"):
            return
        try:
            store = AutomationStore(self.manager.path)
            if delete:
                store.delete(selected.id)
            else:
                store.revoke(selected.id)
            self._refresh()
        except (OSError, sqlite3.Error):
            self.status.setText("Could not update this workflow.")
