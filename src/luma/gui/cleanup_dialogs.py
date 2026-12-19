"""Per-file review, live activity and saved cleanup reports."""

import os
import sqlite3
import subprocess
import sys
from collections import Counter
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from luma.gui.storage_chart import size
from luma.storage import history as h

CHECK = Qt.CheckState.Checked
UNCHECK = Qt.CheckState.Unchecked
ROLE = Qt.ItemDataRole.UserRole
REVEAL = "Show in Finder" if sys.platform == "darwin" else "Show in Explorer"


def reveal(path: Path) -> None:
    platform = sys.platform
    if platform == "darwin":
        subprocess.Popen(["/usr/bin/open", "-R", str(path)])
    elif platform == "win32":
        subprocess.Popen(["explorer.exe", "/select,", str(path)])
    else:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))


def line(value: str = "", name: str = "") -> QLabel:
    text = QLabel()
    text.setTextFormat(Qt.TextFormat.PlainText)
    text.setObjectName(name)
    text.setWordWrap(True)
    text.setMinimumWidth(0)
    text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    text.setText(value)
    return text


def button(title: str, action: Callable) -> QPushButton:
    control = QPushButton(title)
    control.setAutoDefault(False)
    control.clicked.connect(action)
    return control


def tree(parent: QWidget, columns: list[str]) -> QTreeWidget:
    view = QTreeWidget()
    view.setHeaderLabels(columns)
    view.setUniformRowHeights(True)
    view.setMinimumHeight(130)
    view.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    view.header().setStretchLastSection(False)
    view.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
    view.header().setMinimumSectionSize(65)
    for column, width in enumerate((98, 100, 172), 1):
        if column < len(columns):
            view.setColumnWidth(column, width)
    source = parent.window().findChild(QTreeWidget, "storageFiles")
    if source:
        view.setStyleSheet(source.styleSheet())
    return view


def inspector() -> QPlainTextEdit:
    box = QPlainTextEdit()
    box.setReadOnly(True)
    box.setAccessibleName("File details")
    box.setMinimumHeight(110)
    box.setMaximumHeight(166)
    box.setTabChangesFocus(True)
    return box


def facts(item: h.Item) -> str:
    return (f"{item.path}\n{item.kind}  ·  {item.size:,} bytes  ·  Modified {item.modified}\n"
            f"Application  ·  {item.application}\n{item.risk}  ·  {item.reason}\n"
            f"Regeneration  ·  {item.regeneration}")


class Review(QDialog):
    def __init__(self, items: tuple[h.Item, ...], parent: QWidget):
        super().__init__(parent)
        self.setWindowTitle("Review cleanup")
        self.resize(790, 600)
        self.items = items
        self.staging = items[0].destination != h.BIN
        self.leaves: dict[str, QTreeWidgetItem] = {}
        self.folders: dict[Path, QTreeWidgetItem] = {}
        self.by_path = {item.path: item for item in items}
        self.groups: dict[Path, list[h.Item]] = {}
        layout = QVBoxLayout(self)
        layout.setSpacing(9)
        self.summary = line(name="sectionHeading")
        layout.addWidget(self.summary)
        layout.addWidget(line("Only checked files will move. All folders stay in place. Details are saved locally.", "voiceStatus"))
        self.tree = tree(parent, ["File or folder", "Size", "Type", "Modified"])
        self.tree.setAccessibleName("Proposed cleanup")
        self.tree.setColumnWidth(3, 110)
        layout.addWidget(self.tree, 3)
        self.details = inspector()
        layout.addWidget(self.details, 2)
        self.show_file = button(REVEAL, self.reveal_selected)
        actions = QHBoxLayout()
        actions.addWidget(self.show_file)
        actions.addStretch()
        cancel = button("Cancel", self.reject)
        cancel.setDefault(True)
        actions.addWidget(cancel)
        destination = "recovery" if self.staging else h.BIN
        self.approve = button(f"Approve move to {destination}", self.accept)
        self.approve.setProperty("primaryAction", True)
        actions.addWidget(self.approve)
        layout.addLayout(actions)
        base = Path(os.path.commonpath([str(Path(i.path).parent) for i in items]))
        for item in items:
            path = Path(item.path)
            folder = path.parent
            current = base
            for part in ("", *folder.relative_to(base).parts):
                current = current / part
                if current not in self.folders:
                    node = QTreeWidgetItem([current.name or str(current), "", "Folder", "Kept"])
                    node.setData(0, ROLE, str(current))
                    node.setToolTip(0, str(current))
                    if current == base:
                        self.tree.addTopLevelItem(node)
                    else:
                        self.folders[current.parent].addChild(node)
                    self.folders[current] = node
                    self.groups[current] = []
                if item.eligible:
                    self.groups[current].append(item)
            leaf = QTreeWidgetItem([path.name, size(item.size), item.kind, item.modified[:10]])
            leaf.setData(0, ROLE, item.path)
            leaf.setToolTip(0, item.path)
            leaf.setToolTip(3, item.modified)
            if item.eligible:
                leaf.setCheckState(0, CHECK)
            else:
                leaf.setText(3, "Protected")
                leaf.setFlags(leaf.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
            self.folders[folder].addChild(leaf)
            self.leaves[item.path] = leaf
        self.tree.expandAll()
        self.tree.itemChanged.connect(self.changed)
        self.tree.currentItemChanged.connect(self.inspect)
        self.tree.setCurrentItem(next(iter(self.leaves.values())))
        self.update_total()

    def selected(self) -> tuple[h.Item, ...]:
        return tuple(i for i in self.items if i.eligible and self.leaves[i.path].checkState(0) == CHECK)

    def changed(self, node: QTreeWidgetItem) -> None:
        path = node.data(0, ROLE)
        if path not in self.leaves:
            with QSignalBlocker(self.tree):
                for item in self.groups[Path(path)]:
                    self.leaves[item.path].setCheckState(0, node.checkState(0))
        self.tree.setCurrentItem(node)
        self.update_total()

    def update_total(self) -> None:
        selected = self.selected()
        checked = {i.path for i in selected}
        with QSignalBlocker(self.tree):
            for folder, node in self.folders.items():
                group = self.groups[folder]
                if group:
                    count = sum(i.path in checked for i in group)
                    node.setCheckState(0, CHECK if count == len(group) else Qt.CheckState.PartiallyChecked if count else UNCHECK)
                    node.setText(1, size(sum(i.size for i in group if i.path in checked)))
        self.approve.setEnabled(bool(selected))
        estimate = "0 B recovered by staging" if self.staging else (
            f"up to {size(sum(i.allocated or 0 for i in selected))} after emptying {h.BIN}")
        self.summary.setText(f"{len(selected)} selected  ·  {size(sum(i.size for i in selected))}  ·  {estimate}")

    def inspect(self) -> None:
        current = self.tree.currentItem()
        if not current:
            return
        path = current.data(0, ROLE)
        item = self.by_path.get(path)
        if item is None:
            text = f"{path}\nFolder retained. Only listed, checked files are included in this review."
        else:
            if not item.eligible:
                recovery = "Protected. This file will be skipped."
            elif self.staging:
                recovery = f"Restore with Review undo. Recovery path  ·  {item.destination}"
            else:
                recovery = f"Restore from {h.BIN} while retained. Moving frees 0 B immediately."
            text = f"{facts(item)}\n{recovery}"
        self.details.setPlainText(text)

    def reveal_selected(self) -> None:
        current = self.tree.currentItem()
        if current:
            try:
                reveal(Path(current.data(0, ROLE)))
            except OSError:
                QMessageBox.warning(self, REVEAL, "Couldn’t reveal this item.")


class Activity(QDialog):
    stop_requested = Signal()
    progress_received = Signal(object)

    def __init__(self, parent: QWidget, items: tuple[h.Item, ...] = ()):
        super().__init__(parent)
        self.progress_received.connect(self.receive)
        self.running = bool(items)
        self.stopping = False
        self.report: h.Report | None = None
        self.records: dict[str, h.Record] = {}
        self.rows: dict[str, QTreeWidgetItem] = {}
        self.offset = 0
        self.setWindowTitle("Cleanup activity" if items else "Cleanup history")
        self.resize(800, 585)
        layout = QVBoxLayout(self)
        layout.setSpacing(9)
        self.heading = line(name="sectionHeading")
        layout.addWidget(self.heading)
        self.picker = QComboBox(self)
        self.picker.setAccessibleName("Saved cleanup report")
        self.picker.activated.connect(self.choose)
        self.newer = button("Newer", lambda: self.page(-50))
        self.older = button("Older", lambda: self.page(50))
        if not items:
            bar = QHBoxLayout()
            bar.addWidget(self.picker, 1)
            bar.addWidget(self.newer)
            bar.addWidget(self.older)
            layout.addLayout(bar)
        else:
            self.picker.hide()
            self.older.setParent(self)
            self.newer.setParent(self)
            self.older.hide()
            self.newer.hide()
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setFixedHeight(12)
        self.progress.setTextVisible(False)
        layout.addWidget(self.progress)
        self.current = line()
        layout.addWidget(self.current)
        self.totals = line(name="voiceStatus")
        layout.addWidget(self.totals)
        self.tree = tree(parent, ["File", "Size", "Outcome"])
        self.tree.setColumnWidth(2, 188)
        self.tree.setRootIsDecorated(False)
        self.tree.setAccessibleName("Cleanup outcomes")
        self.tree.currentItemChanged.connect(self.inspect)
        layout.addWidget(self.tree, 3)
        self.details = inspector()
        layout.addWidget(self.details, 2)
        buttons = QHBoxLayout()
        self.save = button("Export CSV…", self.export)
        self.save.setEnabled(False)
        buttons.addWidget(self.save)
        buttons.addStretch()
        self.close_button = button("Cancel" if items else "Done", self.reject)
        buttons.addWidget(self.close_button)
        layout.addLayout(buttons)
        if items:
            self.populate(h.initial(items))
            self.current.setText("Rechecking approved files…")
            self.summary()
        else:
            self.page(0)

    def populate(self, records: tuple[h.Record, ...]) -> None:
        self.tree.clear()
        self.rows.clear()
        self.records = {r.item.path: r for r in records}
        self.details.clear()
        for record in records:
            path = record.item.path
            row = QTreeWidgetItem([Path(path).name, size(record.item.size), record.state])
            row.setData(0, ROLE, path)
            row.setToolTip(0, path)
            row.setToolTip(2, record.detail)
            self.tree.addTopLevelItem(row)
            self.rows[path] = row
        if self.rows:
            self.tree.setCurrentItem(next(iter(self.rows.values())))

    def receive(self, record: h.Record) -> None:
        if not self.running:
            return
        path = record.item.path
        self.records[path] = record
        row = self.rows[path]
        row.setText(2, record.state)
        row.setToolTip(2, record.detail)
        if record.state == h.ACTIVE:
            self.current.setText(path)
            self.tree.setCurrentItem(row)
            self.tree.scrollToItem(row)
        self.inspect()
        self.summary()

    def inspect(self) -> None:
        row = self.tree.currentItem()
        if row and (r := self.records.get(row.data(0, ROLE))):
            self.details.setPlainText(f"{r.item.path}\n{r.item.kind}  ·  {r.item.size:,} bytes  ·  {r.item.modified}\n"
                                      f"{r.state}  ·  {r.detail or r.item.reason}\n{r.restoration}\n"
                                      f"Planned destination  ·  {r.item.destination}")

    def summary(self) -> None:
        counts = Counter(r.state for r in self.records.values())
        total = len(self.records)
        done = total - counts[h.PENDING] - counts[h.ACTIVE] - counts[h.CANCELLED]
        percent = 100 * done // max(1, total)
        self.progress.setValue(percent)
        self.progress.setVisible(self.running)
        title = ("Stopping after the current file" if self.stopping else "Cleaning up") if self.running else (
            "Cleanup cancelled" if counts[h.CANCELLED] else "Cleanup report")
        self.heading.setText(f"{title}  ·  {done} of {total} processed  ·  {percent}%")
        moved = counts[h.STAGED] + counts[h.TRASHED]
        staging = any(r.item.destination != h.BIN for r in self.records.values())
        success = f"{moved} moved to recovery" if staging else f"{moved} moved to {h.BIN}"
        recovered = "Unknown" if counts[h.UNKNOWN] else "0 B"
        if counts[h.UNKNOWN]:
            success += f"  ·  {counts[h.UNKNOWN]} unconfirmed"
        self.totals.setText(f"{success}  ·  {counts[h.SKIPPED]} skipped  ·  {counts[h.PROTECTED]} protected  ·  "
                            f"{counts[h.FAILED]} failed  ·  {counts[h.CANCELLED]} cancelled  ·  {recovered} recovered")

    def finish(self, report: h.Report) -> None:
        self.report = report
        self.running = False
        self.setWindowTitle("Cleanup report")
        self.populate(report.records)
        self.summary()
        self.close_button.setEnabled(True)
        self.close_button.setText("Done")
        self.save.setEnabled(True)
        self.current.setText(report.warning or "No permanent deletions. Restoration depends on retained copies.")

    def reject(self) -> None:
        if self.running:
            if self.stopping:
                return
            self.stopping = True
            self.close_button.setEnabled(False)
            self.stop_requested.emit()
            self.summary()
            return
        super().reject()

    def page(self, delta: int) -> None:
        self.offset = max(0, self.offset + delta)
        self.picker.clear()
        try:
            batches = h.batches(self.offset)
        except (OSError, RuntimeError, sqlite3.Error):
            self.unavailable("Cannot read local cleanup history.")
            return
        for identifier, stamp in batches[:50]:
            self.picker.addItem(f"{stamp.replace('T', ' ')}  ·  {identifier[:8]}", identifier)
        self.older.setEnabled(len(batches) > 50)
        self.newer.setEnabled(self.offset > 0)
        if batches:
            self.choose()
        else:
            self.unavailable("No saved cleanups yet.")

    def unavailable(self, message: str) -> None:
        self.report = None
        self.save.setEnabled(False)
        self.heading.setText(message)
        self.progress.hide()
        self.current.clear()
        self.totals.clear()
        self.populate(())

    def choose(self) -> None:
        try:
            self.finish(h.load(self.picker.currentData()))
        except (OSError, RuntimeError, sqlite3.Error, TypeError, ValueError):
            self.unavailable("Cannot read this report.")

    def export(self) -> None:
        report = self.report
        if not report:
            return
        name, _ = QFileDialog.getSaveFileName(self, "Save a new cleanup report", f"Cleanup-{report.identifier[:8]}.csv",
                                              "CSV files (*.csv)", options=QFileDialog.Option.DontConfirmOverwrite)
        if not name:
            return
        path = Path(name)
        if path.suffix.lower() != ".csv":
            path = Path(name + ".csv")
        try:
            h.export(report, path)
        except FileExistsError:
            QMessageBox.warning(self, "Export CSV", "Choose a new file name. Existing files are kept.")
        except (ValueError, OSError):
            QMessageBox.warning(self, "Export CSV", "Export incomplete. Check free space and destination permissions.")
        else:
            self.current.setText(f"Report saved to {path}")
