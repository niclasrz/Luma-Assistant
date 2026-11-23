"""Integrated image conversion panel; all processing remains on the user's machine."""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from luma.converter.images import (
    available_output_formats,
    convert_image,
)


class FileDropLabel(QLabel):
    """Accept local files dragged into the conversion panel."""

    files_dropped = Signal(object)

    def __init__(self) -> None:
        super().__init__("Drop image files here, or choose Add images")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumHeight(92)
        self.setAcceptDrops(True)
        self.setObjectName("dropArea")

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls() and any(url.isLocalFile() for url in event.mimeData().urls()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        paths = [Path(url.toLocalFile()) for url in event.mimeData().urls() if url.isLocalFile()]
        if paths:
            self.files_dropped.emit(paths)
            event.acceptProposedAction()
        else:
            event.ignore()


class ImageConversionWorker(QThread):
    progress = Signal(str)

    def __init__(
        self,
        sources: tuple[Path, ...],
        folder: Path,
        output_format: str,
        max_mb: float | None,
        allow_resize: bool,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.sources = sources
        self.folder = folder
        self.output_format = output_format
        self.max_mb = max_mb
        self.allow_resize = allow_resize

    def run(self) -> None:
        for source in self.sources:
            if self.isInterruptionRequested():
                self.progress.emit("Conversion cancelled.")
                return
            try:
                result = convert_image(
                    source,
                    self.folder,
                    self.output_format,
                    max_mb=self.max_mb,
                    allow_resize=self.allow_resize,
                )
                self.progress.emit(
                    f"{source.name} → {result.output.name} "
                    f"({result.source_bytes / 1_000_000:.2f} → "
                    f"{result.output_bytes / 1_000_000:.2f} MB)"
                )
            except Exception as error:
                logging.getLogger(__name__).exception("Image conversion failed")
                self.progress.emit(f"{source.name}: {type(error).__name__}: {error}")


class ImageConverterPanel(QWidget):
    """Drop, configure, and export images without uploading any content."""

    job_finished = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.worker: ImageConversionWorker | None = None

        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        title = QLabel("Image Converter")
        title.setObjectName("sectionHeading")
        layout.addWidget(title)

        note = QLabel("Conversions run locally. Original files are never overwritten.")
        note.setWordWrap(True)
        layout.addWidget(note)

        self.drop_area = FileDropLabel()
        self.drop_area.files_dropped.connect(self.add_files)
        layout.addWidget(self.drop_area)

        self.files = QListWidget()
        self.files.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        layout.addWidget(self.files)

        file_controls = QHBoxLayout()
        add = QPushButton("Add images")
        add.clicked.connect(self._choose_files)
        file_controls.addWidget(add)
        remove = QPushButton("Remove selected")
        remove.clicked.connect(self._remove_selected)
        file_controls.addWidget(remove)
        layout.addLayout(file_controls)

        format_row = QHBoxLayout()
        format_row.addWidget(QLabel("Output format"))
        self.format = QComboBox()
        self.format.addItems(available_output_formats())
        if self.format.findText("WEBP") >= 0:
            self.format.setCurrentText("WEBP")
        format_row.addWidget(self.format)
        layout.addLayout(format_row)

        size_row = QHBoxLayout()
        size_row.addWidget(QLabel("Max size (MB)"))
        self.max_mb = QDoubleSpinBox()
        self.max_mb.setRange(0, 1000)
        self.max_mb.setDecimals(3)
        self.max_mb.setSingleStep(0.25)
        self.max_mb.setToolTip("0 means no size limit. MB is decimal (1 MB = 1,000,000 bytes).")
        size_row.addWidget(self.max_mb)
        self.resize_allowed = QCheckBox("Allow resizing to meet the cap")
        size_row.addWidget(self.resize_allowed)
        layout.addLayout(size_row)

        folder_row = QHBoxLayout()
        folder_row.addWidget(QLabel("Export folder"))
        self.folder = QLineEdit(str(Path.home() / "Downloads"))
        self.folder.setAccessibleName("Image conversion output folder")
        folder_row.addWidget(self.folder)
        browse = QPushButton("Browse")
        browse.clicked.connect(self._choose_folder)
        folder_row.addWidget(browse)
        layout.addLayout(folder_row)

        controls = QHBoxLayout()
        self.convert_button = QPushButton("Convert locally")
        self.convert_button.clicked.connect(self._convert)
        controls.addWidget(self.convert_button)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self.cancel)
        controls.addWidget(self.cancel_button)
        layout.addLayout(controls)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumHeight(126)
        self.log.setPlaceholderText("Conversion results appear here.")
        layout.addWidget(self.log)

    @property
    def busy(self) -> bool:
        return self.worker is not None

    def add_files(self, files: object) -> None:
        if not isinstance(files, (list, tuple)):
            return
        existing = {self.files.item(i).text() for i in range(self.files.count())}
        for raw in files:
            path = Path(raw)
            if path.is_file() and str(path) not in existing:
                self.files.addItem(str(path))
                existing.add(str(path))

    def _choose_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self, "Choose images", str(Path.home()), "Images (*.*)"
        )
        self.add_files(files)

    def _remove_selected(self) -> None:
        for item in self.files.selectedItems():
            self.files.takeItem(self.files.row(item))

    def _choose_folder(self) -> None:
        selected = QFileDialog.getExistingDirectory(
            self, "Choose export folder", self.folder.text()
        )
        if selected:
            self.folder.setText(selected)

    def _convert(self) -> None:
        if self.busy:
            return
        sources = tuple(Path(self.files.item(i).text()) for i in range(self.files.count()))
        if not sources:
            self.log.appendPlainText("Add at least one image first.")
            return
        output_format = self.format.currentText()
        if not output_format:
            self.log.appendPlainText("No image encoders are available.")
            return
        directory = Path(self.folder.text()).expanduser()
        ceiling = self.max_mb.value() or None
        worker = ImageConversionWorker(
            sources, directory, output_format, ceiling,
            self.resize_allowed.isChecked(), self,
        )
        self.worker = worker
        self.convert_button.setEnabled(False)
        self.cancel_button.setEnabled(True)
        worker.progress.connect(self.log.appendPlainText)
        worker.finished.connect(self._worker_finished)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def cancel(self) -> None:
        if self.worker is not None and self.cancel_button.isEnabled():
            self.worker.requestInterruption()
            self.cancel_button.setEnabled(False)
            self.log.appendPlainText("Stopping after the current image…")

    def _worker_finished(self) -> None:
        self.worker = None
        self.convert_button.setEnabled(True)
        self.cancel_button.setEnabled(False)
        self.log.appendPlainText("Conversion job finished.")
        self.job_finished.emit()
