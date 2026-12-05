"""One background index job with Qt notifications and periodic reconciliation."""

import sqlite3
from contextlib import closing
from pathlib import Path

from PySide6.QtCore import QFileSystemWatcher, QObject, QThread, QTimer, Signal

from luma.search.catalog import configured, indexed_count, synchronize


class IndexWorker(QThread):
    progress = Signal(str)
    result = Signal(str)

    def __init__(self, db_path: Path, rebuild: bool = False, parent: QObject | None = None):
        super().__init__(parent)
        self.db_path = db_path
        self.rebuild = rebuild

    def run(self) -> None:
        try:
            errors = synchronize(self.db_path, self.isInterruptionRequested,
                                 self.progress.emit, self.rebuild)
            count = indexed_count(self.db_path)
            state = "Indexing paused. Use Rebuild File Index to resume." if self.isInterruptionRequested() else "Index updated."
            details = "\n".join(errors[:10])
            if len(errors) > 10:
                details += f"\n{len(errors) - 10:,} more folders could not be read."
            self.result.emit(f"{state} {count:,} files indexed." + (f"\n\n{details}" if details else ""))
        except (OSError, sqlite3.Error, RuntimeError) as error:
            self.result.emit(f"Index unavailable: {error}")


class IndexManager(QObject):
    status = Signal(str)
    stopped = Signal()

    def __init__(self, db_path: Path, parent: QObject | None = None):
        super().__init__(parent)
        self.db_path = db_path
        self.worker: IndexWorker | None = None
        self.closing = False
        self.pending = False
        self.rebuild = False
        self.paused = False
        self.watcher = QFileSystemWatcher(self)
        self.watcher.directoryChanged.connect(lambda path: self.schedule())
        self.debounce = QTimer(self)
        self.debounce.setSingleShot(True)
        self.debounce.setInterval(750)
        self.debounce.timeout.connect(self.refresh)
        self.timer = QTimer(self)
        self.timer.setInterval(60000)
        self.timer.timeout.connect(self.reconcile)

    def reconcile(self) -> None:
        self.refresh()

    def start(self) -> None:
        self.timer.start()
        self.refresh()

    def schedule(self, rebuild: bool = False, resume: bool = False) -> None:
        if resume or rebuild:
            self.paused = False
        if self.closing or self.paused:
            return
        self.pending = True
        self.rebuild = self.rebuild or rebuild
        self.debounce.start()

    def refresh(self) -> None:
        if self.closing or self.paused:
            return
        if self.worker is not None:
            self.pending = True
            return
        try:
            if not configured(self.db_path):
                return
        except (OSError, sqlite3.Error) as error:
            self.status.emit(f"Index unavailable: {error}")
            return
        self.pending = False
        worker = IndexWorker(self.db_path, self.rebuild, self)
        self.worker = worker
        self.rebuild = False
        worker.progress.connect(self.status.emit)
        worker.result.connect(self.status.emit)
        worker.finished.connect(self.finished)
        self.status.emit("Indexing…")
        worker.start()

    def finished(self) -> None:
        worker = self.worker
        if worker is None:
            return
        self.worker = None
        worker.deleteLater()
        if self.closing:
            self.stopped.emit()
            return
        try:
            with closing(sqlite3.connect(self.db_path)) as db:
                paths = [row[0] for row in db.execute("SELECT path FROM directories WHERE mtime >= 0 LIMIT 512")]
        except sqlite3.Error as error:
            self.status.emit(f"Index unavailable: {error}")
            paths = []
        current = {Path(directory): directory for directory in self.watcher.directories()}
        wanted = {Path(directory): directory for directory in paths}
        removed = current.keys() - wanted.keys()
        if removed:
            self.watcher.removePaths(sorted(current[path] for path in removed))
        new_paths = sorted(wanted[path] for path in wanted.keys() - current.keys())
        if new_paths:
            failed_paths = self.watcher.addPaths(new_paths)
            if len(failed_paths) < len(new_paths):
                # Reconcile changes made after the scan and before the watch was installed.
                self.pending = True
        if self.pending and not self.paused:
            self.debounce.start()

    def cancel(self) -> None:
        self.paused = True
        self.pending = False
        self.debounce.stop()
        if self.worker is not None:
            self.worker.requestInterruption()
            self.status.emit("Cancelling indexing… Use Rebuild File Index to resume.")
        else:
            self.status.emit("Indexing paused. Use Rebuild File Index to resume.")

    def shutdown(self) -> None:
        self.closing = True
        self.timer.stop()
        self.debounce.stop()
        if self.worker is not None:
            self.worker.requestInterruption()
        else:
            self.stopped.emit()
