"""Storage navigation, cancellable background jobs and explicit per-file review."""

from __future__ import annotations

import sqlite3
import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QShowEvent
from PySide6.QtWidgets import (
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from luma.gui.cleanup_dialogs import REVEAL, Activity, Review, reveal
from luma.gui.panel_style import PanelColors, chevron
from luma.gui.storage_chart import COLORS, Ring, size
from luma.maintenance import MaintenanceError
from luma.storage import cleanup, history
from luma.storage.details import describe
from luma.storage.policy import LABELS, REASONS, RISKS, Category
from luma.storage.query import (
    MAX_SELECTION,
    ORDER,
    PAGE,
    File,
    Folder,
    Issue,
    Query,
    Row,
)
from luma.storage.scan import Inventory, Summary
from luma.storage.volumes import system_volume, volumes

ROLE = Qt.ItemDataRole.UserRole
CHECK = Qt.CheckState.Checked
BIN = history.BIN


def label(text: str = "") -> QLabel:
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(True)
    widget.setMinimumWidth(0)
    return widget


def row(*widgets: QWidget) -> QHBoxLayout:
    layout = QHBoxLayout()
    for widget in widgets:
        layout.addWidget(widget)
    return layout


def combo(title: str) -> QComboBox:
    widget = QComboBox()
    widget.setAccessibleName(title)
    widget.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    widget.setMinimumContentsLength(5)
    widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    return widget


class Job(QThread):
    progress = Signal(object)

    def __init__(self, parent: QWidget, work: Callable[[Job], object]):
        super().__init__(parent)
        self.work = work
        self.result: object = None
        self.error = ""

    def run(self) -> None:
        try:
            self.result = self.work(self)
        except InterruptedError:
            self.error = "Cancelled."
        except (OSError, ValueError, RuntimeError, sqlite3.Error, MaintenanceError, OverflowError):
            self.error = "Cancelled." if self.isInterruptionRequested() else "Couldn’t finish. Check the drive, permissions and free space."
        except Exception:  # noqa: BLE001 - isolate native adapters at the thread boundary
            # A native adapter may raise a platform-specific exception. Never
            # handle an incomplete operation as a successful job.
            self.error = "Storage operation stopped. Refresh to check the current files."


class StoragePanel(QWidget):
    job_finished = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.job: Job | None = None
        self.scan: Inventory | None = None
        self.summary: Summary | None = None
        self.selected: dict[int, File] = {}
        self.excluded: dict[int, File] = {}
        self.activity: Activity | None = None
        self.minimum = 0
        self.pending = False
        self.started = False
        self.operation = ""
        self.setMinimumWidth(455)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.drive = combo("Storage volume")
        self.drive.addItem("Startup disk" if sys.platform == "darwin" else str(system_volume()), str(system_volume()))
        self.refresh = QPushButton("Refresh")
        self.refresh.clicked.connect(self.start)
        self.stop = QPushButton("Cancel")
        self.stop.clicked.connect(self.cancel)
        self.stop.hide()
        self.details = QPushButton("Details")
        self.details.clicked.connect(self.explain)
        self.details.setEnabled(False)
        layout.addLayout(row(self.drive, self.details, self.refresh, self.stop))
        self.metrics = label()
        self.metrics.setObjectName("sectionHeading")
        layout.addWidget(self.metrics)
        self.ring = Ring()
        self.ring.chosen.connect(self.choose)
        overview = QHBoxLayout()
        overview.addWidget(self.ring)
        legend = QGridLayout()
        legend.setVerticalSpacing(1)
        self.legend: list[tuple[QPushButton, QLabel, QLabel]] = []
        for index in range(6):
            dot, name, amount = QLabel("●"), QPushButton(), QLabel()
            name.setFlat(True)
            name.setStyleSheet("QPushButton {background: transparent; border: none; text-align: left; padding: 1px;} QPushButton:hover {text-decoration: underline;}")
            name.setCursor(Qt.CursorShape.PointingHandCursor)
            name.clicked.connect(lambda _checked=False, b=name: self.choose(int(b.property("kind"))))
            legend.addWidget(dot, index, 0)
            legend.addWidget(name, index, 1)
            legend.addWidget(amount, index, 2, Qt.AlignmentFlag.AlignRight)
            self.legend.append((name, amount, dot))
            dot.hide()
        legend.setColumnStretch(1, 1)
        overview.addLayout(legend, 1)
        layout.addLayout(overview)
        self.status = label("Choose a drive to scan.")
        self.status.setObjectName("voiceStatus")
        layout.addWidget(self.status)
        self.filter = combo("Category or review filter")
        for title, mode in (
            ("All files", "all"), ("Safe to review", "cleanup"), ("Review opportunities", "review"),
            ("System Data components", "system"), ("Old installers", "installers"),
            ("Models to review", "models"), ("Verified duplicates", "duplicates"), ("Inaccessible", "issues"),
        ):
            self.filter.addItem(title, mode)
        for category, title in LABELS.items():
            self.filter.addItem(title, f"category:{int(category)}")
            self.filter.setItemData(self.filter.count()-1, QColor(COLORS[category-1]), Qt.ItemDataRole.DecorationRole)
        self.order = combo("Sort by")
        self.order.addItems(list(ORDER))
        self.folders = QPushButton("Folders")
        self.folders.setCheckable(True)
        layout.addLayout(row(self.filter, self.order, self.folders))
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search names or paths")
        self.search.setClearButtonEnabled(True)
        self.verify = QPushButton("Check duplicates")
        self.verify.setToolTip("Read matching local personal files and compare SHA-256 hashes")
        self.verify.clicked.connect(self.check_duplicates)
        layout.addLayout(row(self.search, self.verify))
        self.tree = QTreeWidget()
        self.tree.setObjectName("storageFiles")
        self.tree.setHeaderLabels(["Name", "On disk", "Modified", "Type"])
        self.tree.setMinimumHeight(150)
        self.tree.setUniformRowHeights(True)
        self.tree.setHorizontalScrollMode(QTreeWidget.ScrollMode.ScrollPerPixel)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col, width in enumerate((94, 98, 66), 1):
            self.tree.setColumnWidth(col, width)
        self.tree.itemExpanded.connect(self.expand)
        self.tree.itemChanged.connect(self.checked)
        self.tree.currentItemChanged.connect(self.describe)
        self.tree.itemActivated.connect(self.activate)
        layout.addWidget(self.tree, 1)
        self.description = label()
        self.description.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.description)
        self.reveal = QPushButton(REVEAL)
        self.reveal.clicked.connect(self.show_file)
        self.clear = QPushButton("Clear")
        self.clear.clicked.connect(self.clear_selection)
        self.review = QPushButton("Review")
        self.review.setProperty("primaryAction", True)
        self.review.clicked.connect(self.confirm)
        self.history = QPushButton("History")
        self.history.clicked.connect(self.open_history)
        layout.addLayout(row(self.reveal, self.history, self.clear, self.review))
        self.delay = QTimer(self, interval=280, singleShot=True)
        self.delay.timeout.connect(self.reload)
        self.search.textChanged.connect(lambda: self.delay.start())
        self.filter.activated.connect(self.filter_changed)
        self.folders.toggled.connect(self.reload)
        self.order.currentIndexChanged.connect(self.reload)
        self.drive.activated.connect(self.start)
        self.controls()

    def set_colors(self, colors: PanelColors) -> None:
        arrow = chevron(colors.text)
        disclosure = (f'QTreeWidget::branch:open:has-children {{image: url("{arrow}");}}' if arrow else "")
        self.tree.setStyleSheet(f"""
            {disclosure}
            QTreeWidget {{background: {colors.field}; border: 1px solid {colors.border};
                         border-radius: 9px; padding: 4px; selection-background-color: {colors.action};
                         selection-color: {colors.action_text};}}
            QTreeWidget::item {{height: 26px;}}
            QHeaderView::section {{background: {colors.control}; color: {colors.secondary};
                                   border: none; padding: 4px; font-weight: 600;}}
            QTreeWidget::indicator {{width: 13px; height: 13px; border-radius: 4px;
                                    border: 1px solid {colors.border}; background: {colors.field};}}
            QTreeWidget::indicator:indeterminate {{background: {colors.secondary}; border: 3px solid {colors.control};}}
            QTreeWidget::indicator:checked {{background: {colors.action}; border: 2px solid {colors.control};}}
        """)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if not self.started:
            self.start()

    @property
    def busy(self) -> bool:
        return self.job is not None

    def controls(self) -> None:
        ready = self.scan is not None and not self.busy
        self.stop.setVisible(self.busy)
        self.refresh.setVisible(not self.busy)
        self.drive.setEnabled(not self.busy)
        self.history.setEnabled(self.operation != "cleanup")
        self.verify.setEnabled(ready)
        self.tree.setEnabled(ready)
        self.review.setEnabled(ready and bool(self.selected))
        self.review.setText(f"Review ({len(self.selected)})" if self.selected else "Review")
        current = self.tree.currentItem()
        self.reveal.setEnabled(ready and current is not None and isinstance(current.data(0, ROLE), (File, Folder)))
        self.clear.setEnabled(ready and bool(self.selected or self.excluded))

    def cancel(self) -> None:
        self.delay.stop()
        self.pending = False
        if self.job:
            self.job.requestInterruption()
            self.status.setText("Stopping…")

    def run(self, name: str, work: Callable[[Job], object], done: Callable) -> None:
        if self.busy:
            return
        self.operation = name
        job = self.job = Job(self, work)
        self.controls()
        job.progress.connect(self.progress)

        def finished() -> None:
            self.job = None
            self.operation = ""
            job.deleteLater()
            if job.error:
                self.status.setText(job.error)
                if name == "cleanup" and self.activity:
                    self.activity.finish(history.Report("", "", tuple(self.activity.records.values()), job.error))
                    self.activity = None
            elif not job.isInterruptionRequested() or name == "cleanup":
                done(job.result)
            else:
                self.status.setText("Cancelled.")
            if self.pending and not self.busy:
                self.reload()
            self.controls()
            self.job_finished.emit()

        job.finished.connect(finished, Qt.ConnectionType.QueuedConnection)
        job.start()

    def progress(self, value) -> None:
        if isinstance(value, history.Record):
            if self.activity:
                self.activity.receive(value)
        elif isinstance(value, Summary):
            self.display(value)
        elif isinstance(value, list):
            selected = self.drive.currentData()
            self.drive.clear()
            for root in value:
                self.drive.addItem("Startup disk" if root == system_volume() and sys.platform == "darwin" else str(root), str(root))
            self.drive.setCurrentIndex(self.drive.findData(selected))
        else:
            self.status.setText(f"Compared {value:,} files…")

    def start(self) -> None:
        if self.busy:
            return
        self.started = True
        root = Path(self.drive.currentData() or str(system_volume()))
        self.scan = None
        self.summary = None
        self.tree.clear()
        self.selected.clear()
        self.excluded.clear()
        self.ring.parts = []
        self.ring.update()
        self.metrics.clear()
        self.details.setEnabled(False)
        for group in self.legend:
            for widget in group:
                widget.hide()
        self.status.setText("Reading storage…")

        def work(job: Job) -> Inventory:
            roots = volumes()
            job.progress.emit(roots)
            if root not in roots:
                raise OSError("Drive disconnected")
            scan = Inventory(root)
            job.progress.emit(Summary(root, scan.summary.disk))
            scan.scan(job.isInterruptionRequested, job.progress.emit)
            return scan

        self.run("scan", work, self.scanned)

    def scanned(self, scan: Inventory) -> None:
        self.scan = scan
        self.display(scan.summary)
        self.reload()

    def display(self, summary: Summary) -> None:
        self.summary = summary
        self.details.setEnabled(True)
        disk = summary.disk
        self.metrics.setText(f"{size(disk.used)} used   ·   {size(disk.free)} available   ·   {size(disk.capacity)} total")
        self.ring.parts = summary.categories.most_common()
        self.ring.update()
        for index, (name, amount, dot) in enumerate(self.legend):
            visible = index < len(self.ring.parts)
            for widget in (name, amount, dot):
                widget.setVisible(visible)
            if visible:
                kind, n = self.ring.parts[index]
                name.setText(LABELS[kind].replace("&", "&&"))
                name.setProperty("kind", int(kind))
                amount.setText(size(n))
                amount.setToolTip(f"{n:,} bytes")
                dot.setStyleSheet(f"color: {COLORS[kind - 1]}")
        stamp = datetime.fromtimestamp(summary.updated).strftime("%H:%M") if summary.complete else "Scanning…"
        self.status.setText(f"{stamp}  ·  {summary.count:,} files  ·  {summary.denied:,} unavailable  ·  Up to {size(summary.safe)} safe to review")

    def explain(self) -> None:
        s = self.summary
        if not s:
            return
        disk = s.disk
        delta = disk.used - s.measured
        text = (f"Volume capacity {disk.capacity:,} B\nUsed {disk.used:,} B  ·  Available {disk.free:,} B\n"
                f"Measured file allocations {s.measured:,} B\nUsed minus measured {delta:+,} B\n\n"
                f"{s.denied:,} inaccessible or changed paths, {s.unknown:,} unknown allocations, "
                f"{s.links:,} repeated hard links and {s.skipped:,} links, special entries or mount boundaries skipped. "
                "The chart counts allocated blocks once per file identity. Sparse files may occupy less than their length. "
                "Metadata, other volumes, protected paths, snapshots, changes during scanning and shared clone blocks can make totals differ.")
        if sys.platform == "darwin":
            text += (f"\n\nAPFS snapshots on this volume · {disk.snapshots if disk.snapshots is not None else 'unknown'}"
                     f"\nAvailable for important usage · {size(disk.important)} (may include purgeable data). "
                     "The startup scan covers the Data volume. The sealed OS volume is separate. System Data groups accessible components only. "
                     "macOS determines its own category and manages snapshots and purgeable space.")
        QMessageBox.information(self, "Storage details", text)

    def choose(self, kind: int) -> None:
        self.request(f"category:{kind}")

    def request(self, mode: str) -> None:
        threshold = mode.removeprefix("over:")
        self.minimum = int(threshold) if mode.startswith("over:") and threshold.isdecimal() else 0
        with QSignalBlocker(self.filter), QSignalBlocker(self.search), QSignalBlocker(self.folders), QSignalBlocker(self.order):
            self.search.clear()
            self.folders.setChecked(False)
            self.order.setCurrentIndex(0)
            self.filter.setCurrentIndex(max(0, self.filter.findData(mode)))
        self.reload()

    def filter_changed(self) -> None:
        self.minimum = 0
        self.reload()

    def reload(self) -> None:
        self.delay.stop()
        mode = self.filter.currentData()
        self.ring.active = Category(int(mode.split(":")[1])) if mode.startswith("category:") else None
        self.ring.update()
        if self.busy:
            self.pending = True
            if self.operation == "query" and self.job:
                self.job.requestInterruption()
            return
        self.pending = False
        self.tree.clear()
        self.description.clear()
        self.tree.setRootIsDecorated(self.folders.isChecked())
        if self.scan:
            self.display(self.scan.summary)
            self.load_page()

    def query(self) -> Query:
        return Query(self.filter.currentData(), self.search.text().strip(), self.order.currentText(), self.minimum)

    def load_page(self, parent: QTreeWidgetItem | None = None, offset: int = 0) -> None:
        scan = self.scan
        if not scan or self.busy:
            return
        query, tree = self.query(), self.folders.isChecked()
        folder = parent.data(0, ROLE) if parent else None
        self.run("query", lambda job: query.page(scan, job.isInterruptionRequested, tree=tree, parent=folder, offset=offset),
                 lambda rows: self.populate(rows, parent, offset))

    def populate(self, rows: list[Row], parent: QTreeWidgetItem | None, offset: int) -> None:
        root = parent or self.tree.invisibleRootItem()
        with QSignalBlocker(self.tree):
            for entry in rows[:PAGE]:
                if isinstance(entry, File):
                    stamp = datetime.fromtimestamp(entry.modified / 1e9).strftime("%Y-%m-%d")
                    item = QTreeWidgetItem([entry.path.name, size(entry.allocated), stamp, entry.path.suffix[1:].upper()])
                    if entry.eligible:
                        item.setCheckState(0, CHECK if entry.key in self.selected else Qt.CheckState.Unchecked)
                    item.setToolTip(1, f"{entry.size:,} logical bytes · {entry.allocated} allocated bytes")
                elif isinstance(entry, Folder):
                    item = QTreeWidgetItem([entry.path.name or str(entry.path), size(entry.allocated), "", "Folder"])
                    item.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator)
                    item.setCheckState(0, Qt.CheckState.Unchecked)
                else:
                    item = QTreeWidgetItem([entry.path.name, "Unknown", "", "Access"])
                item.setData(0, ROLE, entry)
                item.setToolTip(0, str(entry.path))
                root.addChild(item)
            if len(rows) > PAGE:
                more = QTreeWidgetItem(["Show more…"])
                more.setData(0, ROLE, offset + PAGE)
                root.addChild(more)
        if not rows:
            self.description.setText("No matching files." if self.filter.currentData() != "duplicates" else "Use Check duplicates to verify matching files by content.")
        elif not parent and offset == 0:
            hint = {
                "system": "Accessible contributors only. See Details for snapshots and unmeasured usage.",
                "models": "File dates cannot confirm model use. Manage weights in the owning app.",
                "duplicates": "Select a file to see its matching SHA-256 group. Keep at least one copy.",
            }.get(self.filter.currentData(), "Select a file for its path and review status.")
            self.description.setText(f"Logical size above {size(self.minimum)}" if self.minimum else hint)

    def expand(self, item: QTreeWidgetItem) -> None:
        if not item.childCount():
            self.load_page(item)

    def activate(self, item: QTreeWidgetItem) -> None:
        offset = item.data(0, ROLE)
        if type(offset) is int and not self.busy:
            parent = item.parent()
            (parent or self.tree.invisibleRootItem()).removeChild(item)
            self.load_page(parent, offset)

    def describe(self) -> None:
        item = self.tree.currentItem()
        entry = item.data(0, ROLE) if item else None
        text = ""
        if isinstance(entry, File):
            duplicate = f" · SHA-256 group {entry.digest[:12]}" if entry.digest else ""
            text = f"{entry.path}\n{RISKS[entry.risk]} · {REASONS[entry.reason]}{duplicate}"
        elif isinstance(entry, Folder):
            text = f"{entry.path}\nCheck to select matching eligible files only. Folders are never removed."
        elif isinstance(entry, Issue):
            text = f"{entry.path}\nPermission required or unavailable · {entry.message}"
        self.description.setText(text)
        self.controls()

    def checked(self, item: QTreeWidgetItem) -> None:
        entry = item.data(0, ROLE)
        checked = item.checkState(0) == CHECK
        if isinstance(entry, Folder) and self.scan:
            scan, query = self.scan, self.query()

            def select(files: list[File]) -> None:
                if not files or len(files) > MAX_SELECTION or len(self.selected.keys() | self.excluded.keys() | {f.key for f in files}) > MAX_SELECTION:
                    self.description.setText(f"Choose a smaller folder with 1–{MAX_SELECTION} matching files.")
                    with QSignalBlocker(self.tree):
                        item.setCheckState(0, Qt.CheckState.Unchecked)
                    return
                for file in files:
                    self.mark(file, checked)
                count = sum(not f.eligible for f in files)
                if checked:
                    self.description.setText(f"{len(files)-count} eligible files · {count} protected or unavailable. Folders stay in place.")
                self.sync_checks()

            self.run("folder", lambda job: query.page(scan, job.isInterruptionRequested, parent=entry, select=True, include_excluded=True), select)
        elif isinstance(entry, File) and entry.eligible:
            if checked and len(self.selected) + len(self.excluded) >= MAX_SELECTION:
                with QSignalBlocker(self.tree):
                    item.setCheckState(0, Qt.CheckState.Unchecked)
                self.description.setText(f"Review up to {MAX_SELECTION} files at once.")
            else:
                self.mark(entry, checked)
        self.controls()

    def mark(self, entry: File, checked: bool) -> None:
        group = self.selected if entry.eligible else self.excluded
        if checked:
            group[entry.key] = entry
        else:
            group.pop(entry.key, None)

    def sync_checks(self) -> None:
        with QSignalBlocker(self.tree):
            for item in self.tree.findItems("", Qt.MatchFlag.MatchContains | Qt.MatchFlag.MatchRecursive):
                entry = item.data(0, ROLE)
                if isinstance(entry, File) and entry.eligible:
                    item.setCheckState(0, CHECK if entry.key in self.selected else Qt.CheckState.Unchecked)
                elif isinstance(entry, Folder) and not self.selected:
                    item.setCheckState(0, Qt.CheckState.Unchecked)
        self.controls()

    def clear_selection(self) -> None:
        self.selected.clear()
        self.excluded.clear()
        self.sync_checks()

    def check_duplicates(self) -> None:
        scan = self.scan
        if not scan or self.busy:
            return
        self.clear_selection()
        self.status.setText("Comparing same-size local personal files…")
        self.run("duplicates", lambda job: cleanup.duplicates(scan, job.isInterruptionRequested, job.progress.emit),
                 lambda _: self.request("duplicates"))

    def show_file(self) -> None:
        item = self.tree.currentItem()
        entry = item.data(0, ROLE) if item else None
        if not isinstance(entry, (Folder, File)):
            return
        try:
            reveal(entry.path)
        except OSError:
            self.status.setText("Couldn’t reveal this file.")

    def open_history(self) -> None:
        dialog = Activity(self)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.open()

    def confirm(self) -> None:
        scan = self.scan
        if not scan or self.busy or not self.selected:
            return
        proposed = tuple(self.selected.values())
        excluded = tuple(self.excluded.values())
        items = tuple(describe(file) for file in proposed + excluded)
        dialog = Review(items, self)
        accepted = dialog.exec()
        selected = dialog.selected()
        dialog.deleteLater()
        if not accepted or not selected or scan is not self.scan or self.busy or not self.isVisible():
            return
        keys = {i.path for i in selected}
        files = tuple(file for file in proposed if str(file.path) in keys)
        self.activity = Activity(self, selected + tuple(i for i in items if not i.eligible))
        self.activity.stop_requested.connect(self.cancel)
        self.activity.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.activity.open()
        self.status.setText("Rechecking approved files…")
        self.run("cleanup", lambda job: cleanup.apply(scan, files, job.isInterruptionRequested,
                 job.progress.emit, excluded=excluded), self.completed)

    def completed(self, result: history.Report) -> None:
        self.selected.clear()
        self.excluded.clear()
        self.tree.clear()
        self.scan = None
        self.summary = None
        self.details.setEnabled(False)
        self.description.clear()
        self.status.setText(result.warning or f"Moved {result.moved} to {BIN}. Refresh to rescan. See History for details.")
        if self.activity:
            self.activity.finish(result)
            self.activity = None
