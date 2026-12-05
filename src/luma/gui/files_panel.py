"""Search the approved file index and read or summarize local documents."""

import logging
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from PySide6.QtCore import QIODevice, QSaveFile, Qt, QThread, Signal
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import (
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from luma.actions.file_changes import (
    FileChangeError,
    IndexedRename,
    rename_indexed_file,
)
from luma.actions.files import open_file_error
from luma.ai.backend import LocalRuntimeUnavailableError
from luma.ai.context import ContextLimitError
from luma.ai.document_summary import summarize
from luma.converter.detect import dialog_filter
from luma.documents import (
    SUPPORTED_DOCUMENTS,
    DocumentError,
    DocumentText,
    read_document,
)
from luma.search.catalog import configured, indexed_count
from luma.search.matcher import (
    FileMatch,
    can_open_indexed,
    describe_location,
    search_files,
)
from luma.services.logger import log_command

FileAction = Literal["search", "open", "read", "summarize", "rename"]


class FilesWorker(QThread):
    activity = Signal(str, int)
    matches = Signal(object)
    document = Signal(object)
    status = Signal(str)
    renamed = Signal()

    def __init__(
        self, action: FileAction, db_path: Path, text: str, indexed: bool, parent: QWidget | None, *,
        rename: IndexedRename | None = None,
    ) -> None:
        super().__init__(parent)
        self.action, self.db_path, self.text, self.indexed = action, db_path, text, indexed
        self.rename = rename

    def run(self) -> None:
        try:
            if self.action == "rename":
                if not self.indexed or self.rename is None:
                    raise FileChangeError("Select and confirm an indexed file first.")
                began = time.monotonic()
                new = rename_indexed_file(self.rename, self.db_path, self.isInterruptionRequested)
                try:
                    log_command(
                        str(self.rename.source), "RENAME_FILE", str(new), True,
                        (time.monotonic() - began) * 1000, source="files-panel",
                    )
                except OSError:
                    logging.getLogger(__name__).exception("Could not log the file rename")
                self.renamed.emit()
                self.status.emit(f"Renamed to {new.name}. The file index will refresh.")
                self.activity.emit("done", 0)
                return
            if self.action == "search":
                if not configured(self.db_path):
                    raise DocumentError("Configure approved folders before searching.")
                results = search_files(self.text, self.db_path, stop_requested=self.isInterruptionRequested)
                self.matches.emit(results.matches[:50])
                if not results.matches and not indexed_count(self.db_path):
                    self.status.emit("Your file index is empty. Say “Index my files” or use Rebuild File Index.")
                elif len(results.matches) > 50:
                    self.status.emit(f"{len(results.matches):,} matches. Showing the first 50.")
                else:
                    self.status.emit(f"{len(results.matches)} {'match' if len(results.matches) == 1 else 'matches'}.")
                return
            path = Path(self.text)

            def approved() -> bool:
                return not self.indexed or (
                    configured(self.db_path) and can_open_indexed(path, self.db_path)
                )

            if not approved():
                raise DocumentError("This file is no longer available in the approved index.")
            if self.action == "open":
                error = open_file_error(path)
                self.status.emit(error or f"Opened {path.name}.")
                self.activity.emit("error" if error else "done", 0)
                return
            result = read_document(path, approve=approved, stop_requested=self.isInterruptionRequested)
            if self.action == "summarize":
                if not approved():
                    raise DocumentError("This file is no longer available in the approved index.")
                result = summarize(result, self.isInterruptionRequested)
            if self.isInterruptionRequested():
                raise InterruptedError
            self.document.emit(result)
            kind = "Local summary" if self.action == "summarize" else "Extracted text"
            self.status.emit(f"{kind} from {path.name}." + (" This result covers an excerpt." if result.truncated else ""))
            self.activity.emit("done", 0)
        except InterruptedError:
            self.status.emit("File task cancelled.")
            self.activity.emit("cancelled", 0)
        except (DocumentError, FileChangeError, LocalRuntimeUnavailableError, ContextLimitError) as error:
            self.status.emit(str(error))
            self.activity.emit("error", 0)
        except FileNotFoundError:
            message = "Check the selected file and install a chat model in Model Setup." if self.action == "summarize" else (
                "The selected file is no longer available."
            )
            self.status.emit(message)
            self.activity.emit("error", 0)
        except (OSError, sqlite3.Error):
            self.status.emit("Could not access the file or index. Check permissions and try again.")
            self.activity.emit("error", 0)
        except Exception:
            logging.getLogger(__name__).exception("File task failed")
            self.status.emit("Could not complete this file task.")
            self.activity.emit("error", 0)


class FilesPanel(QWidget):
    job_finished = Signal()
    activity = Signal(str, int)

    def __init__(
        self, db_path: Path, parent: QWidget | None = None, *, configure: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.db_path = db_path
        self.worker: FilesWorker | None = None
        self.selected: Path | None = None
        self.indexed = False
        self.router: Callable[[list[Path]], None] | None = None
        self.setAcceptDrops(True)
        layout = QVBoxLayout(self)
        search = QHBoxLayout()
        self.query = QLineEdit()
        self.query.setPlaceholderText("Search approved filenames")
        self.query.setAccessibleName("Search approved filenames")
        self.query.setMaxLength(200)
        self.query.returnPressed.connect(self._search)
        search.addWidget(self.query, 1)
        self.find_button = QPushButton("Find")
        self.find_button.clicked.connect(self._search)
        search.addWidget(self.find_button)
        layout.addLayout(search)
        index_actions = QHBoxLayout()
        if configure is not None:
            folders = QPushButton("Indexed folders…")
            folders.clicked.connect(configure)
            index_actions.addWidget(folders)
        self.rename_button = QPushButton("Rename…")
        self.rename_button.setAccessibleName("Rename the selected indexed file")
        self.rename_button.clicked.connect(self._rename)
        index_actions.addWidget(self.rename_button)
        index_actions.addStretch()
        layout.addLayout(index_actions)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.results = QListWidget()
        self.results.setAccessibleName("Found files")
        self.results.currentItemChanged.connect(self._select)
        splitter.addWidget(self.results)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setAccessibleName("Document text or summary")
        self.preview.setPlaceholderText("Select a document to read its text or summarize it with a local model.")
        splitter.addWidget(self.preview)
        splitter.setSizes([300, 450])
        layout.addWidget(splitter, 1)
        # Two rows keep every action inside the compact panel's width.
        row = QGridLayout()
        self.choose = QPushButton("Choose document…")
        self.open = QPushButton("Open")
        self.read = QPushButton("Read text")
        self.summary = QPushButton("Summarize locally")
        self.export = QPushButton("Export text…")
        self.stop = QPushButton("Cancel")
        for index, (button, slot) in enumerate((
            (self.choose, self._choose), (self.open, lambda: self._act("open")),
            (self.read, lambda: self._act("read")), (self.summary, lambda: self._act("summarize")),
            (self.export, self._export), (self.stop, self.cancel),
        )):
            button.clicked.connect(slot)
            row.addWidget(button, index // 3, index % 3)
        layout.addLayout(row)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self._update_buttons()

    @property
    def busy(self) -> bool:
        return self.worker is not None

    def _update_buttons(self) -> None:
        available = self.selected is not None and not self.busy
        readable = available and self.selected is not None and self.selected.suffix.lower() in SUPPORTED_DOCUMENTS
        self.open.setEnabled(available and self.indexed)
        self.rename_button.setEnabled(available and self.indexed)
        self.read.setEnabled(readable)
        self.summary.setEnabled(readable)
        self.export.setEnabled(available and bool(self.preview.toPlainText()))
        self.choose.setEnabled(not self.busy)
        self.find_button.setEnabled(not self.busy)
        self.results.setEnabled(not self.busy)
        self.stop.setEnabled(self.busy)

    def _select(self, item: QListWidgetItem | None, _previous: QListWidgetItem | None) -> None:
        path = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        self.selected = path if isinstance(path, Path) else None
        self.indexed = self.selected is not None
        self.preview.clear()
        self._update_buttons()

    def _show_matches(self, matches: tuple[FileMatch, ...]) -> None:
        self.activity.emit("files-found", len(matches))
        self.results.clear()
        for match in matches:
            # Duplicate names stay distinguishable by their folder.
            item = QListWidgetItem(f"{match.path.name}  ·  {describe_location(match.path)}")
            item.setToolTip(str(match.path))
            item.setData(Qt.ItemDataRole.UserRole, match.path)
            self.results.addItem(item)
        if matches:
            self.results.setCurrentRow(0)

    def _choose(self) -> None:
        source, _ = QFileDialog.getOpenFileName(
            self, "Choose a local document", "", dialog_filter("Documents", SUPPORTED_DOCUMENTS),
        )
        if source:
            self._receive([Path(source)])

    def _receive(self, paths: list[Path]) -> None:
        if self.router is not None:
            self.router(paths)
        elif paths:
            self.open_document(paths[0])

    def open_document(self, path: Path) -> None:
        """Read a document the user chose or dropped; it is not added to the index."""
        if self.busy:
            return
        self.results.setCurrentRow(-1)
        self.selected, self.indexed = path, False
        self._act("read")

    def search_for(self, query: str) -> None:
        """Fill the search field from a typed or spoken request and run it."""
        self.query.setText(query[:200])
        self.query.setFocus(Qt.FocusReason.OtherFocusReason)
        if query.strip() and not self.busy:
            self._search()

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if not self.busy and any(url.isLocalFile() for url in event.mimeData().urls()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        paths = [Path(url.toLocalFile()) for url in event.mimeData().urls() if url.isLocalFile()]
        if paths:
            event.acceptProposedAction()
            self._receive(paths)

    def _search(self) -> None:
        query = self.query.text().strip()
        if self.busy or not query:
            return
        self._start("search", query, indexed=True)

    def _act(self, action: FileAction) -> None:
        if self.busy or self.selected is None:
            return
        self._start(action, str(self.selected), indexed=self.indexed)

    def _rename(self) -> None:
        source = self.selected
        if source is None or not self.indexed or self.busy:
            return
        stem, entered = QInputDialog.getText(
            self, "Rename indexed file", "New name without the extension", text=source.stem,
        )
        if not entered:
            return
        try:
            proposal = IndexedRename.prepare(source, stem)
        except FileChangeError as error:
            self.status.setText(str(error))
            return
        except OSError:
            self.status.setText("Could not inspect the selected file. Refresh the index and try again.")
            return
        confirm = QMessageBox(self)
        confirm.setWindowTitle("Confirm file rename")
        confirm.setTextFormat(Qt.TextFormat.PlainText)
        confirm.setText(f"Folder\n{source.parent}\n\nCurrent name\n{source.name}\n\nNew name\n{proposal.destination.name}")
        confirm.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        confirm.setDefaultButton(QMessageBox.StandardButton.No)
        if confirm.exec() == QMessageBox.StandardButton.Yes:
            self._start("rename", str(source), indexed=True, rename=proposal)

    def _start(self, action: FileAction, text: str, *, indexed: bool, rename: IndexedRename | None = None) -> None:
        self.worker = worker = FilesWorker(action, self.db_path, text, indexed, self, rename=rename)
        if action != "open":
            self.preview.clear()
        self.status.setText("Summarizing on-device…" if action == "summarize" else "Working…")
        self.activity.emit({"search": "searching-files", "summarize": "generating"}.get(action, "processing"), 0)
        worker.activity.connect(self.activity)
        worker.matches.connect(self._show_matches)
        worker.document.connect(self._display_document)
        worker.renamed.connect(self.results.clear)
        worker.status.connect(self.status.setText)
        worker.finished.connect(self._finished)
        worker.finished.connect(worker.deleteLater)
        self._update_buttons()
        worker.start()

    def _display_document(self, result: DocumentText) -> None:
        self.preview.setPlainText(result.text)

    def _export(self) -> None:
        selected = self.selected
        if selected is None or self.busy:
            return
        name, _ = QFileDialog.getSaveFileName(self, "Export text", selected.stem + "-text.txt", "Text (*.txt)")
        if not name:
            return
        destination = QSaveFile(name)
        try:
            if Path(name).resolve() == selected.resolve():
                raise OSError("Export would overwrite the source")
            if self.indexed and not can_open_indexed(selected, self.db_path):
                raise OSError("Source access was revoked")
            data = self.preview.toPlainText().encode("utf-8")
            if not destination.open(QIODevice.OpenModeFlag.WriteOnly) or destination.write(data) != len(data):
                raise OSError("Export failed")
            if not destination.commit():
                raise OSError("Could not save export")
            self.status.setText("Text exported.")
        except (OSError, RuntimeError, sqlite3.Error):
            destination.cancelWriting()
            self.status.setText("Could not export here. Check access and choose a different destination.")

    def cancel(self) -> None:
        if self.worker is not None:
            self.worker.requestInterruption()
            self.stop.setEnabled(False)
            self.status.setText("Cancelling…")

    def _finished(self) -> None:
        self.worker = None
        self._update_buttons()
        self.job_finished.emit()
