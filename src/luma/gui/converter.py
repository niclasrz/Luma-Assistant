"""Integrated image conversion panel; all processing remains on the user's machine."""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

from PySide6.QtCore import QSettings, QStandardPaths, Qt, QThread, Signal, Slot
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QImage, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from luma.actions.files import reveal_file
from luma.converter.detect import UnsupportedFile, detect, dialog_filter, image_suffixes
from luma.converter.images import (
    LOSSY_FORMATS,
    ClipboardImage,
    ConversionError,
    available_output_formats,
    convert_image,
    load_image_source,
)
from luma.converter.pdf import images_to_pdf
from luma.core.presentation import ResultCard
from luma.paths import application_settings

FOLDER_KEY = "converter/folder"
IMAGE_FORMAT_KEY = "converter/image_format"
# A sensible output when every queued image already has the selected format.
_ALTERNATIVE = {"HEIC": "JPEG", "HEIF": "JPEG", "AVIF": "JPEG", "WEBP": "JPEG", "JPEG": "PNG", "PNG": "JPEG"}
_DETECTED_FORMAT = {"HEIC image": "HEIC", "AVIF image": "AVIF", "WebP image": "WEBP", "PNG image": "PNG",
                    "JPEG image": "JPEG", "GIF image": "GIF", "TIFF image": "TIFF", "BMP image": "BMP"}


def remembered_folder(settings: QSettings | None = None) -> str:
    """The last export folder the user converted into, or Downloads."""
    value = (settings or application_settings()).value(FOLDER_KEY, "", type=str)
    if isinstance(value, str) and value and Path(value).expanduser().is_dir():
        return value
    downloads = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation)
    return downloads or str(Path.home() / "Downloads")


def remember_folder(folder: Path, settings: QSettings | None = None) -> None:
    if folder.is_dir():
        (settings or application_settings()).setValue(FOLDER_KEY, str(folder))


def reveal_label() -> str:
    return {"darwin": "Show in Finder", "win32": "Show in Explorer"}.get(sys.platform, "Show folder")


class RevealButton(QPushButton):
    """Appears after a successful export and selects the newest output file."""

    def __init__(self) -> None:
        super().__init__(reveal_label())
        self.setAccessibleName("Show the converted file")
        self.path: Path | None = None
        self.hide()
        self.clicked.connect(self._reveal)

    def show_for(self, path: Path | None) -> None:
        self.path = path
        self.setEnabled(True)
        self.setToolTip(str(path) if path is not None else "")
        self.setVisible(path is not None)

    def _reveal(self) -> None:
        if self.path is not None and not reveal_file(self.path):
            self.setEnabled(False)
            self.setToolTip("The converted file was moved or deleted.")


class FileDropLabel(QLabel):
    """Accept local files dragged into the conversion panel."""

    files_dropped = Signal(object)

    def __init__(self) -> None:
        super().__init__("Drop files here")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumHeight(52)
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
    saved = Signal(str, object)
    file_finished = Signal(int)
    completed = Signal(bool)

    def __init__(
        self,
        sources: tuple[Path | ClipboardImage, ...],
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
        successful = 0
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
                if isinstance(source, ClipboardImage) and self.output_format == "HEIC":
                    from luma.converter.heif import read_heif

                    with read_heif(result.output) as decoded:
                        verified = decoded.size == (result.width, result.height)
                    output_size = result.output.stat().st_size
                    if not verified or not output_size or output_size != result.output_bytes:
                        raise ConversionError("Luma could not verify the HEIC export. Inspect the output folder.")
                    self.progress.emit(f"Saved verified HEIC · {result.output.absolute()} · {output_size:,} bytes")
                else:
                    self.progress.emit(
                        f"{source.name} → {result.output.name} "
                        f"({result.source_bytes / 1_000_000:.2f} → "
                        f"{result.output_bytes / 1_000_000:.2f} MB, {result.width} × {result.height} px)"
                    )
                successful += 1
                self.saved.emit(str(result.output), result.output_bytes)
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
        self.completed.emit(successful == len(self.sources))

    def _run_pdf(self) -> None:
        paths = tuple(source for source in self.sources if isinstance(source, Path))
        if len(paths) != len(self.sources):
            self.progress.emit("Choose a raster output for clipboard images.")
            self.completed.emit(False)
            return
        try:
            result = images_to_pdf(
                paths, self.folder, max_edge=self.max_edge,
                on_page=lambda page, _total: self.file_finished.emit(page),
                stop_requested=self.isInterruptionRequested,
            )
            output_bytes = result.stat().st_size
            self.progress.emit(f"{result.name} · {len(self.sources)} A4 pages · {output_bytes / 1_000_000:.2f} MB")
            self.saved.emit(str(result), output_bytes)
        except InterruptedError:
            self.progress.emit("PDF creation cancelled.")
            return
        except ConversionError as error:
            self.progress.emit(str(error))
        except OSError:
            self.progress.emit("Could not save the PDF. Check the export folder and available storage.")
        except Exception:
            logging.getLogger(__name__).exception("Could not create PDF from selected images")
            self.progress.emit("Could not create the PDF. Try a smaller set of images.")
        else:
            self.completed.emit(True)
            return
        self.completed.emit(False)


class ImagePreviewWorker(QThread):
    ready = Signal(QImage, str)
    failed = Signal(str)

    def __init__(self, source: Path | ClipboardImage, parent: QWidget) -> None:
        super().__init__(parent)
        self.source = source

    def run(self) -> None:
        try:
            image, size = load_image_source(self.source)
            with closing(image):
                dimensions = f"{image.width:,} × {image.height:,} px · {size:,} bytes"
                image.thumbnail((224, 136))
                with closing(image.convert("RGBA")) as rgba:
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
    task_completed = Signal(bool)
    conversion_progress = Signal(int, int)
    paste_image_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.worker: ImageConversionWorker | None = None
        self.preview_worker: ImagePreviewWorker | None = None
        # The command center sends files of other types to the matching category.
        self.router: Callable[[list[Path]], None] | None = None
        self.settings = application_settings()
        self._saved: list[Path] = []
        self._output_bytes = 0
        self._format_requested = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        self.drop_area = FileDropLabel()
        self.drop_area.files_dropped.connect(self.receive_files)
        layout.addWidget(self.drop_area)

        file_controls = QHBoxLayout()
        self.file_count = QLabel("No files selected")
        file_controls.addWidget(self.file_count)
        file_controls.addStretch()
        paste = QPushButton("Paste image")
        paste.setToolTip("Read the image on the clipboard once.")
        paste.clicked.connect(self.paste_image_requested.emit)
        file_controls.addWidget(paste)
        self.add_button = add = QPushButton("Add files…")
        add.clicked.connect(self._choose_files)
        file_controls.addWidget(add)
        layout.addLayout(file_controls)

        self.queue = QWidget()
        self.queue.hide()
        queue_layout = QVBoxLayout(self.queue)
        queue_layout.setContentsMargins(0, 0, 0, 0)
        self.files = QListWidget()
        self.files.setAccessibleName("Images to convert")
        self.files.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        self.files.setMaximumHeight(60)
        queue_layout.addWidget(self.files)
        self.queue_actions = QWidget()
        self.queue_actions.hide()
        queue_controls = QHBoxLayout(self.queue_actions)
        queue_controls.setContentsMargins(0, 0, 0, 0)
        self.remove_button = QPushButton("Remove")
        self.remove_button.setAccessibleName("Remove selected images")
        self.remove_button.setEnabled(False)
        self.remove_button.clicked.connect(self._remove_selected)
        queue_controls.addWidget(self.remove_button)
        self.preview_button = QPushButton("Preview")
        self.preview_button.setAccessibleName("Preview selected image")
        self.preview_button.setEnabled(False)
        self.preview_button.clicked.connect(self._show_preview)
        self.files.itemSelectionChanged.connect(self._preview_selection_changed)
        queue_controls.addWidget(self.preview_button)
        queue_controls.addStretch()
        queue_layout.addWidget(self.queue_actions)
        self.preview = QLabel()
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setAccessibleName("Image preview")
        self.preview.hide()
        queue_layout.addWidget(self.preview)
        self.preview_status = QLabel()
        self.preview_status.setTextFormat(Qt.TextFormat.PlainText)
        self.preview_status.setWordWrap(True)
        self.preview_status.hide()
        self.queue_actions.setVisible(bool(self.files.selectedItems()))
        queue_layout.addWidget(self.preview_status)
        layout.addWidget(self.queue)

        format_row = QHBoxLayout()
        format_row.addWidget(QLabel("Format"))
        self.format = QComboBox()
        self.format.setAccessibleName("Image output format")
        self.format.addItems(available_output_formats())
        self.format.addItem("PDF")
        saved_format = self.settings.value(IMAGE_FORMAT_KEY, "", type=str)
        for preferred in (saved_format, "WEBP"):
            if isinstance(preferred, str) and preferred and self.format.findText(preferred) >= 0:
                self.format.setCurrentText(preferred)
                break
        format_row.addWidget(self.format)
        format_row.addStretch()
        self.options_button = QToolButton()
        self.options_button.setText("Options")
        self.options_button.setCheckable(True)
        format_row.addWidget(self.options_button)
        layout.addLayout(format_row)

        self.options = QWidget()
        self.options.hide()
        self.options_button.toggled.connect(self.options.setVisible)
        form = QFormLayout(self.options)
        form.setContentsMargins(0, 0, 0, 0)
        self.quality = QSpinBox()
        self.quality.setAccessibleName("Lossy image quality")
        self.quality.setRange(1, 100)
        self.quality.setValue(85)
        form.addRow("Quality", self.quality)

        self.max_mb = QDoubleSpinBox()
        self.max_mb.setRange(0, 1000)
        self.max_mb.setDecimals(6)
        self.max_mb.setSingleStep(0.25)
        self.max_mb.setAccessibleName("Maximum export size in decimal megabytes")
        self.max_mb.setToolTip("0 means no size limit. MB is decimal (1 MB = 1,000,000 bytes).")
        form.addRow("Max size (MB)", self.max_mb)
        self.resize_allowed = QCheckBox("Allow resizing to meet the limit")
        form.addRow(self.resize_allowed)

        self.max_edge = QSpinBox()
        self.max_edge.setAccessibleName("Maximum length of longest image edge")
        self.max_edge.setRange(0, 16_384)
        self.max_edge.setSpecialValueText("Original")
        self.max_edge.setSuffix(" px")
        form.addRow("Longest edge", self.max_edge)
        self.keep_exif = QCheckBox("Keep EXIF metadata")
        self.keep_exif.setToolTip("Camera metadata can include capture location.")
        form.addRow(self.keep_exif)

        folder_row = QHBoxLayout()
        self.folder = QLineEdit(remembered_folder(self.settings))
        self.folder.setAccessibleName("Image conversion output folder")
        self.folder.setToolTip("Converted files are saved here. Originals are never changed.")
        folder_row.addWidget(self.folder)
        browse = QPushButton("Browse")
        browse.clicked.connect(self._choose_folder)
        folder_row.addWidget(browse)
        form.addRow("Export folder", folder_row)
        layout.addWidget(self.options)

        controls = QHBoxLayout()
        self.convert_button = QPushButton("Convert")
        self.convert_button.setProperty("primaryAction", True)
        self.convert_button.setEnabled(False)
        self.convert_button.setToolTip("Original files stay intact.")
        self.convert_button.clicked.connect(self._convert)
        controls.addWidget(self.convert_button)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setEnabled(False)
        self.cancel_button.hide()
        self.cancel_button.clicked.connect(self.cancel)
        controls.addWidget(self.cancel_button)
        self.reveal_button = RevealButton()
        controls.addWidget(self.reveal_button)
        controls.addStretch()
        self.progress_bar = QProgressBar()
        self.progress_bar.setAccessibleName("Image conversion progress")
        self.progress_bar.setVisible(False)
        layout.addLayout(controls)
        layout.addWidget(self.progress_bar)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumHeight(126)
        self.log.setAccessibleName("Conversion results")
        self.log.hide()
        layout.addWidget(self.log)
        layout.addStretch()
        self.format.currentTextChanged.connect(self._update_format_controls)
        self.format.activated.connect(lambda _index: setattr(self, "_format_requested", True))
        self._update_format_controls(self.format.currentText())

    @property
    def busy(self) -> bool:
        return self.worker is not None or self.preview_worker is not None

    def _preview_selection_changed(self) -> None:
        self.preview.clear()
        self.preview.hide()
        self.preview_status.clear()
        self.preview_status.hide()
        self.remove_button.setEnabled(bool(self.files.selectedItems()) and not self.busy)
        self.preview_button.setEnabled(len(self.files.selectedItems()) == 1 and not self.busy)

    def _show_preview(self) -> None:
        selected = self.files.selectedItems()
        if self.busy or len(selected) != 1:
            return
        worker = ImagePreviewWorker(self._source(selected[0]), self)
        self.preview_worker = worker
        self.preview.clear()
        self.preview_status.setText("Reading image…")
        self.preview_status.show()
        self.files.setEnabled(False)
        self.preview_button.setEnabled(False)
        self.convert_button.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self.cancel_button.show()
        worker.ready.connect(self._preview_ready)
        worker.failed.connect(self.preview_status.setText)
        worker.finished.connect(self._preview_finished)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _preview_ready(self, image: QImage, details: str) -> None:
        if self.preview_worker is not None and not self.preview_worker.isInterruptionRequested():
            self.preview.setPixmap(QPixmap.fromImage(image))
            self.preview.show()
            self.preview_status.setText(details)

    def _preview_finished(self) -> None:
        self.preview_worker = None
        self.files.setEnabled(True)
        self.preview_button.setEnabled(len(self.files.selectedItems()) == 1)
        self._update_queue()
        self.cancel_button.setEnabled(False)
        self.cancel_button.hide()
        self.job_finished.emit()

    def receive_files(self, files: object) -> None:
        """Files from the drop area or the file dialog; other types go to their category."""
        if not isinstance(files, (list, tuple)):
            return
        paths = [Path(raw) for raw in files]
        if self.router is not None:
            self.router(paths)
        else:
            self.add_files(paths)

    def add_files(self, files: object) -> None:
        if not isinstance(files, (list, tuple)):
            return
        existing = {self.files.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.files.count())}
        for raw in files:
            path = Path(raw)
            if path.is_file() and str(path) not in existing:
                item = QListWidgetItem(path.name)
                item.setData(Qt.ItemDataRole.UserRole, str(path))
                item.setToolTip(str(path))
                self.files.addItem(item)
                existing.add(str(path))
        self._update_queue()
        self._suggest_format()

    def request_format(self, output_format: str) -> bool:
        """Select an output named in a typed or spoken request."""
        index = self.format.findText(output_format)
        if index < 0 or self.busy:
            return False
        self.format.setCurrentIndex(index)
        self._format_requested = True
        return True

    def _suggest_format(self) -> None:
        """Avoid a no-op conversion when every queued image already has the chosen format."""
        if self._format_requested or self.busy:
            return
        current = self.format.currentText()
        formats = set()
        for index in range(self.files.count()):
            source = self._source(self.files.item(index))
            if not isinstance(source, Path):
                return
            try:
                formats.add(_DETECTED_FORMAT.get(detect(source).name))
            except UnsupportedFile:
                return
        alternative = _ALTERNATIVE.get(current)
        if formats == {current} and alternative and self.format.findText(alternative) >= 0:
            self.format.setCurrentText(alternative)
            self._log(f"The files are already {current}. Output format set to {alternative}.")

    @staticmethod
    def _source(item: QListWidgetItem) -> Path | ClipboardImage:
        value = item.data(Qt.ItemDataRole.UserRole)
        return value if isinstance(value, ClipboardImage) else Path(value)

    def add_clipboard_image(self, image: ClipboardImage, *, heic: bool = False) -> bool:
        if self.busy or (heic and self.format.findText("HEIC") < 0):
            return False
        if heic:
            self.format.setCurrentText("HEIC")
        item = QListWidgetItem(image.name)
        item.setData(Qt.ItemDataRole.UserRole, image)
        self.files.addItem(item)
        self.files.clearSelection()
        self.files.setCurrentItem(item)
        self._update_queue()
        self._show_preview()
        return True

    def _update_queue(self) -> None:
        count = self.files.count()
        self.file_count.setText(f"{count} {'file' if count == 1 else 'files'} selected" if count else "No files selected")
        self.queue.setVisible(count > 0)
        self.convert_button.setEnabled(count > 0 and not self.busy)

    def _log(self, message: str) -> None:
        self.log.show()
        self.log.appendPlainText(message)

    def _choose_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self, "Choose files to convert", str(Path.home()), dialog_filter("Images", image_suffixes()),
        )
        self.receive_files(files)

    def _remove_selected(self) -> None:
        if self.busy:
            return
        for item in self.files.selectedItems():
            self.files.takeItem(self.files.row(item))
        self._update_queue()

    def _choose_folder(self) -> None:
        selected = QFileDialog.getExistingDirectory(
            self, "Choose export folder", self.folder.text()
        )
        if selected:
            self.folder.setText(selected)
            remember_folder(Path(selected), self.settings)

    def _update_format_controls(self, output_format: str) -> None:
        is_pdf = output_format == "PDF"
        self.quality.setEnabled(output_format in LOSSY_FORMATS)
        self.keep_exif.setEnabled(not is_pdf)
        self.max_mb.setEnabled(not is_pdf)
        self.resize_allowed.setEnabled(not is_pdf)
        self.convert_button.setText("Create PDF" if is_pdf else "Convert")
        self.convert_button.setToolTip("Combine the listed images into one A4 document." if is_pdf else "Original files stay intact.")

    def _convert(self) -> None:
        if self.busy:
            return
        sources = tuple(self._source(self.files.item(i)) for i in range(self.files.count()))
        if not sources:
            self._log("Add at least one image first.")
            return
        output_format = self.format.currentText()
        if output_format == "PDF" and any(isinstance(source, ClipboardImage) for source in sources):
            self._log("Choose a raster output for clipboard images.")
            return
        if not output_format:
            self._log("No image encoders are available.")
            return
        directory = Path(self.folder.text()).expanduser()
        if directory.exists() and not directory.is_dir():
            self._log("The export folder is a file. Choose Browse in Options to pick a folder.")
            self.options_button.setChecked(True)
            return
        self.settings.setValue(IMAGE_FORMAT_KEY, output_format)
        self._saved.clear()
        self._output_bytes = 0
        self.reveal_button.show_for(None)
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
        self.cancel_button.show()
        self.progress_bar.setRange(0, len(sources))
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(True)
        worker.progress.connect(self._log)
        worker.saved.connect(self._on_saved)
        worker.file_finished.connect(self._on_conversion_progress)
        worker.completed.connect(self.task_completed)
        worker.finished.connect(self._worker_finished)
        worker.finished.connect(worker.deleteLater)
        self.conversion_progress.emit(0, len(sources))
        worker.start()

    @Slot(str, object)
    def _on_saved(self, path: str, output_bytes: int) -> None:
        self._saved.append(Path(path))
        self._output_bytes += output_bytes

    @property
    def last_result_card(self) -> ResultCard | None:
        if self.worker is None or not self._saved:
            return None
        count = len(self._saved)
        return ResultCard("Conversion complete", (
            f"{count} {self.worker.output_format} {'file' if count == 1 else 'files'}",
            f"{self._output_bytes:,} bytes written",
        ))

    @Slot(int)
    def _on_conversion_progress(self, completed: int) -> None:
        self.progress_bar.setValue(completed)
        self.conversion_progress.emit(completed, self.progress_bar.maximum())

    def cancel(self) -> None:
        if self.preview_worker is not None:
            self.preview_worker.requestInterruption()
            self.cancel_button.setEnabled(False)
            self.preview_status.setText("Cancelling preview…")
            return
        if self.worker is not None and self.cancel_button.isEnabled():
            self.worker.requestInterruption()
            self.cancel_button.setEnabled(False)
            self._log("Stopping after the current encoding step…")

    def _worker_finished(self) -> None:
        self.worker = None
        self.preview_button.setEnabled(len(self.files.selectedItems()) == 1)
        self._update_queue()
        self.cancel_button.setEnabled(False)
        self.cancel_button.hide()
        self.progress_bar.hide()
        if self._saved:
            folder = self._saved[-1].parent
            remember_folder(folder, self.settings)
            count = len(self._saved)
            self._log(f"Saved {count} {'file' if count == 1 else 'files'} in {folder}")
            self.reveal_button.show_for(self._saved[-1])
        else:
            self._log("Conversion job finished.")
        self.job_finished.emit()
