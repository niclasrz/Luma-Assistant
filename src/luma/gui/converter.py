"""Integrated image conversion panel; all processing remains on the user's machine."""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QImage, QPixmap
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
    QProgressBar,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from luma.converter.images import (
    LOSSY_FORMATS,
    ConversionError,
    available_output_formats,
    convert_image,
    load_static_image,
)
from luma.converter.pdf import images_to_pdf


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
    file_finished = Signal(int)

    def __init__(
        self,
        sources: tuple[Path, ...],
        folder: Path,
        output_format: str,
        max_mb: float | None,
        allow_resize: bool,
        parent: QWidget | None = None,
        *,
        quality: int = 85,
        max_edge: int | None = None,
        preserve_exif: bool = False,
    ) -> None:
        super().__init__(parent)
        self.sources = sources
        self.folder = folder
        self.output_format = output_format
        self.max_mb = max_mb
        self.allow_resize = allow_resize
        self.quality = quality
        self.max_edge = max_edge
        self.preserve_exif = preserve_exif

    def run(self) -> None:
        if self.output_format == "PDF":
            self._run_pdf()
            return
        for count, source in enumerate(self.sources, start=1):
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
                    quality=self.quality,
                    max_edge=self.max_edge,
                    preserve_exif=self.preserve_exif,
                    stop_requested=self.isInterruptionRequested,
                )
                self.progress.emit(
                    f"{source.name} → {result.output.name} "
                    f"({result.source_bytes / 1_000_000:.2f} → "
                    f"{result.output_bytes / 1_000_000:.2f} MB, {result.width} × {result.height} px)"
                )
                for notice in result.notices:
                    self.progress.emit(f"{source.name}: {notice}")
            except InterruptedError:
                self.progress.emit("Conversion cancelled.")
                return
            except (ConversionError, OSError) as error:
                message = str(error) if isinstance(error, ConversionError) else "Check the file and export folder."
                self.progress.emit(f"{source.name}: {message}")
            except Exception:
                logging.getLogger(__name__).exception("Image conversion failed")
                self.progress.emit(f"{source.name}: Conversion failed. Try another output format.")
            self.file_finished.emit(count)

    def _run_pdf(self) -> None:
        try:
            result = images_to_pdf(
                self.sources, self.folder, max_edge=self.max_edge,
                on_page=lambda page, _total: self.file_finished.emit(page),
                stop_requested=self.isInterruptionRequested,
            )
            self.progress.emit(
                f"{result.name} · {len(self.sources)} A4 pages · {result.stat().st_size / 1_000_000:.2f} MB"
            )
        except InterruptedError:
            self.progress.emit("PDF creation cancelled.")
        except ConversionError as error:
            self.progress.emit(str(error))
        except OSError:
            self.progress.emit("Could not save the PDF. Check the export folder and available storage.")
        except Exception:
            logging.getLogger(__name__).exception("Could not create PDF from selected images")
            self.progress.emit("Could not create the PDF. Try a smaller set of images.")


class ImagePreviewWorker(QThread):
    ready = Signal(QImage, str)
    failed = Signal(str)

    def __init__(self, source: Path, parent: QWidget) -> None:
        super().__init__(parent)
        self.source = source

    def run(self) -> None:
        try:
            image, size = load_static_image(self.source)
            dimensions = f"{image.width:,} × {image.height:,} px · {size:,} bytes"
            image.thumbnail((224, 136))
            rgba = image.convert("RGBA")
            preview = QImage(
                rgba.tobytes(), rgba.width, rgba.height, rgba.width * 4, QImage.Format.Format_RGBA8888,
            ).copy()
            if not self.isInterruptionRequested():
                self.ready.emit(preview, dimensions)
        except (ConversionError, OSError, ValueError) as error:
            self.failed.emit(str(error))


class ImageConverterPanel(QWidget):
    """Drop, configure, and export images without uploading any content."""

    job_finished = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.worker: ImageConversionWorker | None = None
        self.preview_worker: ImagePreviewWorker | None = None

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
        self.files.setAccessibleName("Images to convert")
        self.files.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        images_row = QHBoxLayout()
        images_row.addWidget(self.files, 1)
        preview_column = QVBoxLayout()
        self.preview = QLabel()
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setMinimumSize(170, 90)
        self.preview.setAccessibleName("Image preview")
        preview_column.addWidget(self.preview)
        self.preview_status = QLabel()
        self.preview_status.setTextFormat(Qt.TextFormat.PlainText)
        self.preview_status.setWordWrap(True)
        preview_column.addWidget(self.preview_status)
        images_row.addLayout(preview_column)
        layout.addLayout(images_row)

        file_controls = QHBoxLayout()
        add = QPushButton("Add images")
        add.clicked.connect(self._choose_files)
        file_controls.addWidget(add)
        remove = QPushButton("Remove selected")
        remove.clicked.connect(self._remove_selected)
        file_controls.addWidget(remove)
        self.preview_button = QPushButton("Preview selected image")
        self.preview_button.setEnabled(False)
        self.preview_button.clicked.connect(self._show_preview)
        self.files.itemSelectionChanged.connect(self._preview_selection_changed)
        file_controls.addWidget(self.preview_button)
        layout.addLayout(file_controls)

        format_row = QHBoxLayout()
        format_row.addWidget(QLabel("Output format"))
        self.format = QComboBox()
        self.format.setAccessibleName("Image output format")
        self.format.addItems(available_output_formats())
        self.format.addItem("PDF")
        if self.format.findText("WEBP") >= 0:
            self.format.setCurrentText("WEBP")
        format_row.addWidget(self.format)
        format_row.addWidget(QLabel("Quality"))
        self.quality = QSpinBox()
        self.quality.setAccessibleName("Lossy image quality")
        self.quality.setRange(1, 100)
        self.quality.setValue(85)
        format_row.addWidget(self.quality)
        layout.addLayout(format_row)

        size_row = QHBoxLayout()
        size_row.addWidget(QLabel("Max size (MB)"))
        self.max_mb = QDoubleSpinBox()
        self.max_mb.setRange(0, 1000)
        self.max_mb.setDecimals(6)
        self.max_mb.setSingleStep(0.25)
        self.max_mb.setAccessibleName("Maximum export size in decimal megabytes")
        self.max_mb.setToolTip("0 means no size limit. MB is decimal (1 MB = 1,000,000 bytes).")
        size_row.addWidget(self.max_mb)
        self.resize_allowed = QCheckBox("Allow resizing to meet the cap")
        size_row.addWidget(self.resize_allowed)
        layout.addLayout(size_row)

        details = QHBoxLayout()
        details.addWidget(QLabel("Longest edge"))
        self.max_edge = QSpinBox()
        self.max_edge.setAccessibleName("Maximum length of longest image edge")
        self.max_edge.setRange(0, 16_384)
        self.max_edge.setSpecialValueText("Original")
        self.max_edge.setSuffix(" px")
        details.addWidget(self.max_edge)
        self.keep_exif = QCheckBox("Keep EXIF metadata")
        self.keep_exif.setToolTip("Camera metadata can include capture location.")
        details.addWidget(self.keep_exif)
        layout.addLayout(details)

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
        self.progress_bar = QProgressBar()
        self.progress_bar.setAccessibleName("Image conversion progress")
        self.progress_bar.setVisible(False)
        controls.addWidget(self.progress_bar)
        layout.addLayout(controls)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumHeight(126)
        self.log.setPlaceholderText("Conversion results appear here.")
        layout.addWidget(self.log)
        self.format.currentTextChanged.connect(self._update_format_controls)
        self._update_format_controls(self.format.currentText())

    @property
    def busy(self) -> bool:
        return self.worker is not None or self.preview_worker is not None

    def _preview_selection_changed(self) -> None:
        self.preview.clear()
        self.preview_status.clear()
        self.preview_button.setEnabled(len(self.files.selectedItems()) == 1 and not self.busy)

    def _show_preview(self) -> None:
        selected = self.files.selectedItems()
        if self.busy or len(selected) != 1:
            return
        worker = ImagePreviewWorker(Path(selected[0].text()), self)
        self.preview_worker = worker
        self.preview.clear()
        self.preview_status.setText("Reading image…")
        self.files.setEnabled(False)
        self.preview_button.setEnabled(False)
        self.convert_button.setEnabled(False)
        self.cancel_button.setEnabled(True)
        worker.ready.connect(self._preview_ready)
        worker.failed.connect(self.preview_status.setText)
        worker.finished.connect(self._preview_finished)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _preview_ready(self, image: QImage, details: str) -> None:
        if self.preview_worker is not None and not self.preview_worker.isInterruptionRequested():
            self.preview.setPixmap(QPixmap.fromImage(image))
            self.preview_status.setText(details)

    def _preview_finished(self) -> None:
        self.preview_worker = None
        self.files.setEnabled(True)
        self.preview_button.setEnabled(len(self.files.selectedItems()) == 1)
        self.convert_button.setEnabled(True)
        self.cancel_button.setEnabled(False)
        self.job_finished.emit()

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

    def _update_format_controls(self, output_format: str) -> None:
        is_pdf = output_format == "PDF"
        self.quality.setEnabled(output_format in LOSSY_FORMATS)
        self.keep_exif.setEnabled(not is_pdf)
        self.max_mb.setEnabled(not is_pdf)
        self.resize_allowed.setEnabled(not is_pdf)
        self.convert_button.setText("Create PDF" if is_pdf else "Convert locally")
        self.convert_button.setToolTip("Combine the listed images into one A4 document." if is_pdf else "")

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
        ceiling = (self.max_mb.value() or None) if self.max_mb.isEnabled() else None
        worker = ImageConversionWorker(
            sources, directory, output_format, ceiling,
            self.resize_allowed.isChecked(), self,
            quality=self.quality.value(), max_edge=self.max_edge.value() or None,
            preserve_exif=self.keep_exif.isChecked(),
        )
        self.worker = worker
        self.preview_button.setEnabled(False)
        self.convert_button.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self.progress_bar.setRange(0, len(sources))
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(True)
        worker.progress.connect(self.log.appendPlainText)
        worker.file_finished.connect(self.progress_bar.setValue)
        worker.finished.connect(self._worker_finished)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def cancel(self) -> None:
        if self.preview_worker is not None:
            self.preview_worker.requestInterruption()
            self.cancel_button.setEnabled(False)
            self.preview_status.setText("Cancelling preview…")
            return
        if self.worker is not None and self.cancel_button.isEnabled():
            self.worker.requestInterruption()
            self.cancel_button.setEnabled(False)
            self.log.appendPlainText("Stopping after the current encoding step…")

    def _worker_finished(self) -> None:
        self.worker = None
        self.preview_button.setEnabled(len(self.files.selectedItems()) == 1)
        self.convert_button.setEnabled(True)
        self.cancel_button.setEnabled(False)
        self.log.appendPlainText("Conversion job finished.")
        self.job_finished.emit()
