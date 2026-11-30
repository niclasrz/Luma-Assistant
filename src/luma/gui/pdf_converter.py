"""Run PDF conversions outside the GUI thread."""

import logging
from collections.abc import Callable
from enum import StrEnum
from pathlib import Path

from PySide6.QtCore import Qt, QThread, Signal, Slot
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from luma.converter.detect import dialog_filter
from luma.converter.images import ConversionError
from luma.converter.pdf import export_pdf_pages
from luma.converter.pdf_tools import extract_pdf_images, optimize_pdf
from luma.core.presentation import ResultCard
from luma.gui.converter import RevealButton, remember_folder, remembered_folder
from luma.paths import application_settings

OPERATION_KEY = "converter/pdf_operation"


class PdfOperation(StrEnum):
    PAGES = "pages"
    IMAGES = "images"
    OPTIMIZE = "optimize"


class PdfExportWorker(QThread):
    progress = Signal(int, int)
    saved = Signal(str, object)
    result = Signal(str)
    completed = Signal(bool)

    def __init__(self, source: Path, destination: Path, dpi: int, operation: PdfOperation, parent: QWidget) -> None:
        super().__init__(parent)
        self.source = source
        self.destination = destination
        self.dpi = dpi
        self.operation = operation

    def run(self) -> None:
        try:
            if self.operation == PdfOperation.OPTIMIZE:
                path, before, after = optimize_pdf(
                    self.source, self.destination, stop_requested=self.isInterruptionRequested,
                )
                self.result.emit(f"Saved {path}\n{before:,} → {after:,} bytes")
                self.saved.emit(str(path), ResultCard("PDF optimized", (f"{after:,} bytes written",)))
            elif self.operation == PdfOperation.IMAGES:
                images = extract_pdf_images(
                    self.source, self.destination, stop_requested=self.isInterruptionRequested,
                )
                self.result.emit(f"Extracted {len(images)} images to {images[0].parent}")
                self.saved.emit(str(images[0]), ResultCard("PDF image export complete", (f"{len(images)} images",)))
            else:
                files = export_pdf_pages(
                    self.source, self.destination, dpi=self.dpi, on_page=self.progress.emit,
                    stop_requested=self.isInterruptionRequested,
                )
                self.result.emit(f"Exported {len(files)} pages to {files[0].parent}")
                self.saved.emit(str(files[0]), ResultCard("PDF export complete", (f"{len(files)} PNG pages",)))
        except InterruptedError:
            self.result.emit("PDF operation cancelled.")
            return
        except ConversionError as error:
            self.result.emit(str(error))
        except OSError:
            self.result.emit("Check the export folder and available storage.")
        except Exception:
            logging.getLogger(__name__).exception("PDF operation failed")
            self.result.emit("The PDF operation failed. Try a smaller PDF or another output folder.")
        else:
            self.completed.emit(True)
            return
        self.completed.emit(False)


class PdfConverterPanel(QWidget):
    job_finished = Signal()
    task_completed = Signal(bool)
    conversion_progress = Signal(int, int)
    last_result_card: ResultCard | None = None

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.worker: PdfExportWorker | None = None
        self.router: Callable[[list[Path]], None] | None = None
        self.settings = application_settings()
        self.setAcceptDrops(True)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.operation = QComboBox()
        self.operation.addItem("Pages to PNG", PdfOperation.PAGES)
        self.operation.addItem("Extract embedded images", PdfOperation.IMAGES)
        self.operation.addItem("Optimize file size", PdfOperation.OPTIMIZE)
        self.operation.setAccessibleName("PDF operation")
        self.operation.setCurrentIndex(max(0, self.operation.findData(self.settings.value(OPERATION_KEY, "", type=str))))
        form.addRow("Operation", self.operation)
        self.source = QLineEdit()
        self.source.setAccessibleName("PDF file to export")
        self.source.setPlaceholderText("Drop a PDF here or choose Browse")
        self.source.returnPressed.connect(self._start)
        self.folder = QLineEdit(remembered_folder(self.settings))
        self.folder.setAccessibleName("PDF export folder")
        for label, field, choose in (
            ("PDF file", self.source, self._choose_pdf), ("Export folder", self.folder, self._choose_folder),
        ):
            row = QHBoxLayout()
            row.addWidget(field)
            browse = QPushButton("Browse…")
            browse.setAccessibleName(f"Browse for {label.lower()}")
            browse.clicked.connect(choose)
            row.addWidget(browse)
            form.addRow(label, row)
        self.dpi = QSpinBox()
        self.dpi.setRange(72, 240)
        self.dpi.setValue(144)
        self.dpi.setAccessibleName("PDF export DPI")
        form.addRow("Resolution (DPI)", self.dpi)
        layout.addLayout(form)
        self.note = QLabel()
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        buttons = QHBoxLayout()
        self.export = QPushButton("Export pages")
        self.export.clicked.connect(self._start)
        buttons.addWidget(self.export)
        self.stop = QPushButton("Cancel")
        self.stop.setEnabled(False)
        self.stop.clicked.connect(self.cancel)
        buttons.addWidget(self.stop)
        self.reveal = RevealButton()
        buttons.addWidget(self.reveal)
        buttons.addStretch()
        layout.addLayout(buttons)
        self.progress = QProgressBar()
        self.progress.setAccessibleName("PDF export progress")
        self.progress.hide()
        layout.addWidget(self.progress)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        layout.addStretch()
        self.operation.currentIndexChanged.connect(self._refresh_operation)
        self._refresh_operation()

    @property
    def busy(self) -> bool:
        return self.worker is not None

    def _choose_pdf(self) -> None:
        path, _filter = QFileDialog.getOpenFileName(
            self, "Choose PDF", self.source.text(), dialog_filter("PDF files", (".pdf",)),
        )
        if path:
            self._receive([Path(path)])

    def _receive(self, paths: list[Path]) -> None:
        if self.router is not None:
            self.router(paths)
        elif paths:
            self.set_source(paths[0])

    def set_source(self, path: Path, operation: PdfOperation | None = None) -> None:
        if self.busy:
            return
        self.source.setText(str(path))
        if operation is not None:
            self.operation.setCurrentIndex(self.operation.findData(operation))
        self.reveal.show_for(None)
        self.status.setText(f"{path.name} is ready. Select {self.export.text()} to start.")
        self.export.setFocus(Qt.FocusReason.OtherFocusReason)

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

    def _choose_folder(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Choose export folder", self.folder.text())
        if path:
            self.folder.setText(path)
            remember_folder(Path(path), self.settings)

    def _refresh_operation(self) -> None:
        operation = PdfOperation(self.operation.currentData())
        self.dpi.setEnabled(operation == PdfOperation.PAGES)
        label, note = {
            PdfOperation.PAGES: ("Export pages", "Render each page to a PNG."),
            PdfOperation.IMAGES: ("Extract images", "Save embedded images and masks as PNG. Requires pdfimages."),
            PdfOperation.OPTIMIZE: (
                "Optimize PDF", "Save a smaller copy with searchable text and original image resolution. Requires qpdf.",
            ),
        }[operation]
        self.export.setText(label)
        self.note.setText(note)

    def _start(self) -> None:
        if self.busy:
            return
        if not self.source.text().strip() or not self.folder.text().strip():
            self.status.setText("Choose a PDF file and an export folder.")
            return
        folder = Path(self.folder.text()).expanduser()
        if folder.exists() and not folder.is_dir():
            self.status.setText("The export folder is a file. Choose Browse to pick a folder.")
            return
        self.settings.setValue(OPERATION_KEY, str(self.operation.currentData()))
        self.reveal.show_for(None)
        worker = PdfExportWorker(
            Path(self.source.text()).expanduser(), Path(self.folder.text()).expanduser(), self.dpi.value(),
            PdfOperation(self.operation.currentData()), self,
        )
        self.worker = worker
        self.operation.setEnabled(False)
        self.export.setEnabled(False)
        self.stop.setEnabled(True)
        self.status.setText("Opening PDF…")
        self.progress.setRange(0, 0)
        self.progress.show()
        worker.result.connect(self.status.setText)
        self.last_result_card = None
        worker.saved.connect(self._on_saved)
        worker.completed.connect(self.task_completed)
        worker.progress.connect(self._on_progress)
        self.conversion_progress.emit(0, 0)
        worker.finished.connect(self._finished)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    @Slot(str, object)
    def _on_saved(self, path: str, card: ResultCard) -> None:
        output = Path(path)
        self.last_result_card = card
        self.reveal.show_for(output)
        remember_folder(output.parent, self.settings)

    def _on_progress(self, page: int, total: int) -> None:
        self.progress.setRange(0, total)
        self.progress.setValue(page)
        self.conversion_progress.emit(page, total)

    def cancel(self) -> None:
        if self.worker is not None and self.stop.isEnabled():
            self.worker.requestInterruption()
            self.stop.setEnabled(False)
            self.status.setText("Stopping the PDF operation…")

    def _finished(self) -> None:
        self.worker = None
        self.operation.setEnabled(True)
        self.export.setEnabled(True)
        self.stop.setEnabled(False)
        self.progress.hide()
        self.job_finished.emit()
