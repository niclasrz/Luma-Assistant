"""Temporary maintenance review inside Luma's existing compact panel."""

from __future__ import annotations

import sqlite3
from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QObject, QStandardPaths, Qt, QThread, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from luma.gui.cleanup_dialogs import Activity, Review
from luma.maintenance import MaintenanceError, Mode
from luma.maintenance.journal import Journal, Outcome
from luma.maintenance.native import DirectoryId, directory_id
from luma.maintenance.plans import Approval, Plan, Snapshot, Step, inspect, preview
from luma.maintenance.scope import RECOVERY, Cancel, Scope
from luma.maintenance.updates import UpdateReport, check_updates
from luma.storage import history
from luma.storage.details import recovery_items

_TITLES = {
    "updates": "App updates", "large": "Large files", "storage": "Storage in the selected folder",
    "downloads": "Organize Downloads", "desktop": "Organize Desktop", "duplicates": "Duplicate files",
    "preview": "Review cleanup candidates",
}
_MIB = 1024 * 1024


def open_journal() -> Journal:
    """The private journal that records every approved move so it can be undone."""
    directory = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation)
    if not directory:
        raise MaintenanceError("The private maintenance journal location is unavailable.")
    return Journal(Path(directory).resolve() / "Luma-Assistant" / "maintenance" / "journal.sqlite3")


class MaintenanceJob(QThread):
    completed = Signal(object, str)

    def __init__(self, operation: Callable[[Cancel], object], parent: QObject) -> None:
        super().__init__(parent)
        self.operation = operation

    def run(self) -> None:
        try:
            result = self.operation(self.isInterruptionRequested)
        except InterruptedError:
            self.completed.emit(None, "Review cancelled.")
        except MaintenanceError as error:
            self.completed.emit(None, str(error))
        except (OSError, ValueError, sqlite3.Error, ImportError, RuntimeError, TypeError, AttributeError):
            self.completed.emit(None, "Luma could not complete this step safely. Check permissions and try again.")
        else:
            self.completed.emit(result, "")


class MaintenancePanel(QWidget):
    back_requested = Signal()
    job_finished = Signal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.mode: Mode = "storage"
        self.worker: MaintenanceJob | None = None
        self.snapshot: Snapshot | None = None
        self.scope: Scope | None = None
        self.plan: Plan | None = None
        self.recovery: tuple[Path, DirectoryId] | None = None
        self._generation = 0
        self.activity: Activity | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.title = QLabel()
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.title)
        self.status = QLabel(wordWrap=True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setAccessibleName("Maintenance status")
        layout.addWidget(self.status)

        self.listing = QListWidget()
        self.listing.setWordWrap(True)
        self.listing.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.listing.setAccessibleName("Maintenance review")
        self.listing.itemChanged.connect(self._controls)
        layout.addWidget(self.listing, 1)

        tools = QHBoxLayout()
        self.choose = QPushButton("Choose folder…")
        self.choose.clicked.connect(self._choose_folder)
        tools.addWidget(self.choose)
        self.check = QPushButton("Check now")
        self.check.clicked.connect(self._check)
        tools.addWidget(self.check)
        self.review = QPushButton("Preview selected…")
        self.review.clicked.connect(self.review_selection)
        tools.addWidget(self.review)
        self.undo = QPushButton("Review undo…")
        self.undo.clicked.connect(self._undo)
        tools.addWidget(self.undo)
        layout.addLayout(tools)

        controls = QHBoxLayout()
        self.apply = QPushButton("Approve and move…")
        self.apply.clicked.connect(self._apply)
        controls.addWidget(self.apply)
        self.open_recovery = QPushButton("Open recovery folder")
        self.open_recovery.clicked.connect(self._open_recovery)
        controls.addWidget(self.open_recovery)
        self.cancel = QPushButton("Cancel")
        self.cancel.clicked.connect(self._cancel)
        controls.addWidget(self.cancel)
        controls.addStretch()
        back = QPushButton("Back to chat")
        back.clicked.connect(self.back_requested.emit)
        controls.addWidget(back)
        layout.addLayout(controls)
        self._controls()

    @property
    def busy(self) -> bool:
        return self.worker is not None

    def begin(self, mode: Mode) -> None:
        self.clear()
        self.mode = mode
        self.title.setText(_TITLES[mode])
        if mode == "updates":
            self.status.setText("Check official package sources for updates. The check may contact those sources.")
        elif mode == "downloads":
            self.status.setText("Confirm your Downloads folder. Review and select files before any move.")
        elif mode == "desktop":
            self.status.setText("Review the proposed moves for your Desktop. Nothing moves until you approve.")
        else:
            self.status.setText("Choose a local folder to inspect. Cleanup stages selected files for recovery.")
        self._controls()
        self.focus_input()

    def focus_input(self) -> None:
        if not self.busy:
            button = self.apply if self.plan is not None else self.check if self.mode == "updates" else self.choose
            button.setFocus(Qt.FocusReason.ShortcutFocusReason)

    def clear(self) -> None:
        self._generation += 1
        if self.worker is not None:
            self.worker.requestInterruption()
        self.snapshot = self.scope = self.plan = self.recovery = None
        self.listing.clear()
        self.status.clear()
        self._controls()

    @Slot()
    def _controls(self) -> None:
        updates = self.mode == "updates"
        ready = not self.busy
        self.choose.setVisible(not updates and self.plan is None)
        self.choose.setEnabled(ready)
        self.check.setVisible(updates)
        self.check.setEnabled(ready)
        self.review.setVisible(not updates and self.snapshot is not None and self.plan is None)
        self.review.setEnabled(ready and bool(self._checked()))
        self.undo.setVisible(not updates and self.scope is not None and self.plan is None)
        self.undo.setEnabled(ready)
        self.apply.setVisible(self.plan is not None)
        self.apply.setEnabled(ready)
        self.open_recovery.setVisible(self.recovery is not None)
        self.open_recovery.setEnabled(ready)
        self.cancel.setEnabled(self.busy or self.plan is not None)
        self.listing.setEnabled(ready)

    def _checked(self) -> tuple[str, ...]:
        chosen = []
        for row in range(self.listing.count()):
            item = self.listing.item(row)
            if item is not None and item.checkState() == Qt.CheckState.Checked:
                name = item.data(Qt.ItemDataRole.UserRole)
                if isinstance(name, str):
                    chosen.append(name)
        return tuple(chosen)

    def _choose_folder(self) -> None:
        location = {
            "downloads": QStandardPaths.StandardLocation.DownloadLocation,
            "desktop": QStandardPaths.StandardLocation.DesktopLocation,
        }.get(self.mode, QStandardPaths.StandardLocation.HomeLocation)
        folder = QFileDialog.getExistingDirectory(
            self, "Approve a folder to inspect", QStandardPaths.writableLocation(location),
            QFileDialog.Option.ShowDirsOnly | QFileDialog.Option.DontResolveSymlinks,
        )
        if folder:
            self._scan(Path(folder))

    def _scan(self, selected: Path) -> None:
        self.clear()
        mode = self.mode
        self._start(lambda cancelled: inspect(Scope.grant(selected), mode, cancelled), "Inspecting the approved folder…",
                    self._show_snapshot)

    def _check(self) -> None:
        self.clear()
        self._start(check_updates, "Checking supported update sources…", self._show_updates)

    def _show_updates(self, result: object) -> None:
        assert isinstance(result, UpdateReport)
        packages = sorted(result.packages, key=lambda package: (
            not package.status.startswith("Update"), package.name.casefold(),
        ))
        for package in packages:
            version = package.installed + (f" → {package.available}" if package.available else "")
            self.listing.addItem(f"{package.name} · {version}\n{package.status} · {package.source}")
        updates = sum(package.status.startswith("Update") for package in packages)
        self.status.setText(
            f"{result.provider} reported {updates} update(s) across {len(packages)} verified package(s). "
            f"Unavailable or ambiguous records: {result.unsupported}. Other installation sources are outside this check.",
        )

    def _show_snapshot(self, result: object) -> None:
        assert isinstance(result, Snapshot)
        self.snapshot, self.scope = result, result.scope
        self.listing.clear()
        groups = {name: index + 1 for index, group in enumerate(result.duplicates) for name in group}
        categories: Counter[str] = Counter()
        entries = sorted(
            result.entries,
            key=lambda entry: (groups.get(entry.name, 0), -entry.identity.size, entry.name.casefold()),
        )
        for entry in entries:
            categories[entry.category] += entry.identity.size
            prefix = f"Group {groups[entry.name]} · " if entry.name in groups else ""
            suffix = " · report only" if not entry.movable else ""
            location = f" → {entry.category}/" if self.mode in ("downloads", "desktop") and entry.movable else ""
            item = QListWidgetItem(
                f"{entry.name}\n{prefix}{entry.category} · {entry.identity.size / _MIB:,.1f} MiB{location}{suffix}",
            )
            item.setData(Qt.ItemDataRole.UserRole, entry.name)
            if entry.movable:
                item.setCheckState(Qt.CheckState.Unchecked)
            else:
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
            self.listing.addItem(item)
        measured = sum(categories.values())
        note = " Scan capped." if result.incomplete else ""
        breakdown = ", ".join(f"{name} {size / _MIB:,.1f} MiB" for name, size in categories.most_common(3))
        allocated = [entry.allocated for entry in result.entries if entry.allocated is not None]
        disk = f" · {sum(allocated) / _MIB:,.1f} MiB allocated" if entries and len(allocated) == len(entries) else ""
        detail = f" Largest categories: {breakdown}." if breakdown else ""
        self.status.setText(f"{result.scope.path}\n{len(result.entries)} top-level files · {measured / _MIB:,.1f} MiB "
                            f"logical{disk} · {result.skipped} skipped.{note}{detail}")
        self._controls()

    def review_selection(self) -> None:
        snapshot = self.snapshot
        chosen = self._checked()
        if snapshot is None or not chosen:
            self.status.setText("Select files to see a proposed move. Cleanup keeps selected files recoverable.")
            return
        self._start(lambda cancelled: preview(snapshot, chosen, cancelled), "Verifying the selected names…", self._show_plan)

    def _journal(self) -> Journal:
        return open_journal()

    def review_plan(self, plan: Plan) -> None:
        """Show a plan proposed elsewhere, such as in the Dynamic Island, for a full review."""
        self.clear()
        self.scope = plan.scope
        self._show_plan(plan)

    def _undo(self) -> None:
        scope = self.scope
        if scope is not None:
            self._start(lambda cancelled: self._journal().restore_preview(scope, cancelled),
                        "Checking the recovery journal…", self._show_plan)

    def _show_plan(self, result: object) -> None:
        if result is None:
            self.status.setText("No restorable batch was found for this folder.")
            return
        assert isinstance(result, Plan)
        self.plan = result
        self.listing.clear()
        for step in result.steps:
            self.listing.addItem(f"{'/'.join(step.source)}\n→ {'/'.join(step.destination)}")
        size = sum(step.identity.size for step in result.steps)
        instruction = {
            "organize": "Organize into the listed folders.",
            "quarantine": "Stage in a recovery folder. This frees 0 MiB immediately.",
            "restore": "Restore to the listed names.",
        }[result.action]
        self.status.setText(f"{result.scope.path}\n{len(result.steps)} files · {size / _MIB:,.1f} MiB logical. {instruction}")
        self._controls()

    def _apply(self) -> None:
        plan = self.plan
        if plan is None or self.busy:
            return
        if plan.action == "quarantine":
            self._review_cleanup(plan)
            return
        decision = QMessageBox.question(
            self, "Approve the reviewed file moves?",
            f"Move {len(plan.steps)} selected file(s) to the exact destinations shown in the preview?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        )
        if decision != QMessageBox.StandardButton.Yes or plan is not self.plan:
            return
        approval = Approval(plan)
        self._start(lambda cancelled: self._journal().apply(plan, approval, cancelled), "Moving the approved files…",
                    lambda result: self._show_outcome(plan, result))

    def _review_cleanup(self, proposed: Plan) -> None:
        review = Review(recovery_items(proposed), self)
        accepted = review.exec()
        items = review.selected()
        review.deleteLater()
        if not accepted or not items or self.plan is not proposed or self.busy or not self.isVisible():
            return
        paths = {item.path for item in items}
        steps = tuple(step for step in proposed.steps if str(proposed.scope.path.joinpath(*step.source)) in paths)
        plan = replace(proposed, steps=steps)
        approval = Approval(plan)
        activity = self.activity = Activity(self, items)
        activity.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        activity.stop_requested.connect(self._cancel)
        activity.open()
        batch = history.Batch(items, activity.progress_received.emit)

        def progress(step: Step, state: str, detail: str) -> None:
            states = {"checking": history.ACTIVE, "skipped": history.SKIPPED, "moved": history.STAGED,
                      "cancelled": history.CANCELLED, "failed": history.FAILED}
            batch.update(str(plan.scope.path.joinpath(*step.source)), states[state], detail)

        def stage(cancelled: Cancel) -> tuple[Outcome, history.Report]:
            result = Outcome((), (), uncertain=True)

            def execute() -> None:
                nonlocal result
                result = self._journal().apply(plan, approval, cancelled, progress)
                if result.uncertain:
                    raise MaintenanceError("Recovery move or journal write could not be verified.")

            return result, batch.run(execute)

        def finish(value: object) -> None:
            assert isinstance(value, tuple)
            result, report = value
            self.activity = None
            activity.finish(report)
            self._show_outcome(plan, result)

        self._start(stage, "Moving approved files to recovery…", finish)

    def _show_outcome(self, plan: Plan, result: object) -> None:
        assert isinstance(result, Outcome)
        self.plan = None
        self.snapshot = None
        self.listing.clear()
        for step in result.moved:
            self.listing.addItem(f"Moved {'/'.join(step.source)}\n→ {'/'.join(step.destination)}")
        for name in result.skipped:
            self.listing.addItem(f"Skipped {name} · changed, unavailable or destination in use")
        note = " Cancelled. Completed moves can be reviewed for undo." if result.cancelled else ""
        if result.uncertain:
            note = " Stopped because a move or journal write could not be verified. Review recovery."
        if plan.action == "quarantine" and result.moved:
            path = plan.scope.path / result.moved[0].destination[0]
            if path.name.startswith(RECOVERY):
                try:
                    self.recovery = path, directory_id(plan.scope, path)
                except (OSError, MaintenanceError):
                    self.recovery = None
        self.status.setText(f"{len(result.moved)} verified move(s), {len(result.skipped)} skipped.{note}")
        self._controls()

    def _open_recovery(self) -> None:
        if self.scope is None or self.recovery is None:
            return
        path, expected = self.recovery
        try:
            self.scope.check()
            if directory_id(self.scope, path) != expected:
                raise MaintenanceError("The recovery folder changed.")
        except (OSError, MaintenanceError):
            self.status.setText("The recovery folder is no longer available.")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def _cancel(self) -> None:
        if self.worker is not None:
            self.worker.requestInterruption()
            return
        self.plan = None
        if self.snapshot is not None:
            self._show_snapshot(self.snapshot)
        else:
            self.listing.clear()
            self.status.setText("Preview cancelled. Your files were left in place.")
        self._controls()

    def _start(self, operation: Callable[[Cancel], object], note: str, complete: Callable[[object], None]) -> None:
        if self.worker is not None:
            return
        generation = self._generation
        self.status.setText(note)
        worker = self.worker = MaintenanceJob(operation, self)

        def result(value: object, error: str) -> None:
            if generation == self._generation or self.activity is not None:
                if error:
                    self.status.setText(error)
                    if self.activity:
                        self.activity.finish(history.Report("", "", tuple(self.activity.records.values()), error))
                        self.activity = None
                else:
                    complete(value)

        worker.completed.connect(result, Qt.ConnectionType.QueuedConnection)
        worker.finished.connect(self._finished)
        worker.finished.connect(worker.deleteLater)
        worker.start()
        self._controls()

    @Slot()
    def _finished(self) -> None:
        self.worker = None
        self._controls()
        self.job_finished.emit()
