"""Transient screenshot review, OCR and image understanding in the compact panel."""

from __future__ import annotations

from collections.abc import Callable
from io import BytesIO
from pathlib import Path

from PIL import Image
from PySide6.QtCore import (
    QIODevice,
    QPointF,
    QRectF,
    QSaveFile,
    QSettings,
    Qt,
    QThread,
    QTimer,
    Signal,
    Slot,
)
from PySide6.QtGui import (
    QColor,
    QGuiApplication,
    QImage,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from luma.clipboard import ClipboardError, read_current
from luma.gui.clipboard_history import _EXCLUDED, _app_ids
from luma.integrations.cloud_ai import CloudConfig, CloudError, CloudProvider
from luma.integrations.credentials import CredentialError
from luma.integrations.http import NetworkError
from luma.screen import (
    Cancelled,
    Capture,
    Mode,
    ScreenError,
    open_image,
    png_bytes,
    recognize,
    start_capture,
    summarize,
    validate_capture,
)
from luma.screen.vision import ApprovedImageRequest, LocalVision, vision_image
from luma.selection import MAX_SELECTION_UNITS

_FULL = (0.0, 0.0, 1.0, 1.0)


def crop_box(size: tuple[int, int], region: tuple[float, float, float, float]) -> tuple[int, int, int, int]:
    from math import ceil, floor

    width, height = size
    left, top, right, bottom = region
    x1, y1 = max(0, min(width - 1, floor(left * width))), max(0, min(height - 1, floor(top * height)))
    return x1, y1, max(x1 + 1, min(width, ceil(right * width))), max(y1 + 1, min(height, ceil(bottom * height)))


class CropPreview(QWidget):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setMinimumHeight(125)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("Screenshot crop. Drag an area or use arrows to trim. Shift and arrows move the area. Home resets.")
        self.pixmap = QPixmap()
        self.region = _FULL
        self.anchor: QPointF | None = None

    def set_image(self, image: Image.Image | None) -> None:
        self.region = _FULL
        self.anchor = None
        self.pixmap = QPixmap()
        if image is not None:
            with image.copy() as preview:
                preview.thumbnail((1200, 800), Image.Resampling.LANCZOS)
                self.pixmap = QPixmap.fromImage(QImage.fromData(png_bytes(preview)))
        self.setVisible(image is not None)
        self.update()

    def _bounds(self) -> QRectF:
        size = self.pixmap.size()
        if size.isEmpty():
            return QRectF()
        size.scale(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
        return QRectF((self.width() - size.width()) / 2, (self.height() - size.height()) / 2, size.width(), size.height())

    def paintEvent(self, event) -> None:
        if self.pixmap.isNull():
            return
        painter = QPainter(self)
        bounds = self._bounds()
        left, top, right, bottom = self.region
        selected = QRectF(
            bounds.x() + left * bounds.width(), bounds.y() + top * bounds.height(),
            (right - left) * bounds.width(), (bottom - top) * bounds.height(),
        )
        painter.drawPixmap(bounds, self.pixmap, QRectF(self.pixmap.rect()))
        painter.fillRect(bounds, QColor(0, 0, 0, 120))
        painter.save()
        painter.setClipRect(selected)
        painter.drawPixmap(bounds, self.pixmap, QRectF(self.pixmap.rect()))
        painter.restore()
        painter.setPen(QPen(QColor("#68d4ff") if self.hasFocus() else QColor("#ffffff"), 2))
        painter.drawRect(selected.adjusted(1, 1, -1, -1))
        painter.end()

    def _point(self, point: QPointF) -> QPointF:
        bounds = self._bounds()
        return QPointF(
            min(1.0, max(0.0, (point.x() - bounds.x()) / bounds.width())),
            min(1.0, max(0.0, (point.y() - bounds.y()) / bounds.height())),
        )

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._bounds().contains(event.position()):
            self.anchor = self._point(event.position())
            self.setFocus()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self.anchor is not None:
            self._drag(event.position())

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self.anchor is not None and event.button() == Qt.MouseButton.LeftButton:
            self._drag(event.position())
            self.anchor = None

    def _drag(self, position: QPointF) -> None:
        anchor = self.anchor
        if anchor is None or self.pixmap.isNull():
            return
        point = self._point(position)
        if abs(point.x() - anchor.x()) < 0.002 or abs(point.y() - anchor.y()) < 0.002:
            return
        self.region = (
            min(point.x(), anchor.x()), min(point.y(), anchor.y()),
            max(point.x(), anchor.x()), max(point.y(), anchor.y()),
        )
        self.update()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        directions = {Qt.Key.Key_Left.value: (-1, 0), Qt.Key.Key_Right.value: (1, 0),
                      Qt.Key.Key_Up.value: (0, -1), Qt.Key.Key_Down.value: (0, 1)}
        if key == Qt.Key.Key_Home.value:
            self.region = _FULL
        elif key in directions:
            dx, dy = directions[key]
            left, top, right, bottom = self.region
            step = 0.025
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                mx = min(1 - right, max(-left, dx * step))
                my = min(1 - bottom, max(-top, dy * step))
                self.region = left + mx, top + my, right + mx, bottom + my
            else:
                self.region = (
                    min(right - step, left + step) if dx < 0 else left,
                    min(bottom - step, top + step) if dy < 0 else top,
                    max(left + step, right - step) if dx > 0 else right,
                    max(top + step, bottom - step) if dy > 0 else bottom,
                )
        else:
            super().keyPressEvent(event)
            return
        event.accept()
        self.update()


class ScreenJob(QThread):
    completed = Signal(object, str)

    def __init__(self, job: Callable[[Cancelled], object], parent: QWidget) -> None:
        super().__init__(parent)
        self.job = job

    def run(self) -> None:
        try:
            result = self.job(self.isInterruptionRequested)
            if self.isInterruptionRequested():
                if isinstance(result, Image.Image):
                    result.close()
                return
            self.completed.emit(result, "")
        except InterruptedError:
            return
        except (ScreenError, ClipboardError, CloudError, CredentialError, NetworkError) as error:
            if not self.isInterruptionRequested():
                self.completed.emit(None, str(error))
        except (ImportError, RuntimeError, OSError, ValueError, TypeError, AttributeError, KeyError, IndexError, MemoryError):
            if not self.isInterruptionRequested():
                self.completed.emit(None, "The screenshot could not be processed with this configuration.")


class ScreenPanel(QWidget):
    back_requested = Signal()
    job_finished = Signal()
    native_ready = Signal(int, object, str)

    def __init__(self, settings: QSettings, parent: QWidget) -> None:
        super().__init__(parent)
        self.settings = settings
        self.mode: Mode = "extract"
        self._capture: Capture | None = None
        self._masked: list[tuple[QWidget, float]] = []
        self._generation = 0
        self._image: Image.Image | None = None
        self._text = ""
        self._answer = ""
        self._showing_text = False
        self._analyze_text_after_ocr = False
        self.worker: ScreenJob | None = None
        self._expiry = QTimer(self, singleShot=True, interval=60_000)
        self._expiry.timeout.connect(self._expire)
        self.native_ready.connect(self._captured, Qt.ConnectionType.QueuedConnection)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        sources = QHBoxLayout()
        self.capture = QPushButton("Choose screen source…")
        self.capture.clicked.connect(self._pick)
        sources.addWidget(self.capture)
        self.choose = QPushButton("Open image…")
        self.choose.clicked.connect(self._choose)
        sources.addWidget(self.choose)
        self.paste = QPushButton("Paste image")
        self.paste.clicked.connect(self._paste)
        sources.addWidget(self.paste)
        layout.addLayout(sources)

        self.status = QLabel(wordWrap=True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.status)
        self.preview = CropPreview(self)
        layout.addWidget(self.preview, 1)

        process = QHBoxLayout()
        self.language = QComboBox()
        self.language.setAccessibleName("OCR language")
        for label, value in (("English + German", "en-de"), ("English", "en"), ("German", "de")):
            self.language.addItem(label, value)
        process.addWidget(self.language)
        self.extract = QPushButton("Extract text")
        self.extract.clicked.connect(self._extract)
        process.addWidget(self.extract)
        self.analyze = QPushButton("Explain visually")
        self.analyze.clicked.connect(self._visual)
        process.addWidget(self.analyze)
        layout.addLayout(process)

        self.output = QPlainTextEdit(readOnly=True)
        self.output.setAccessibleName("Screenshot result")
        self.output.setMinimumHeight(92)
        layout.addWidget(self.output, 1)
        exports = QHBoxLayout()
        self.copy = QPushButton("Copy text")
        self.copy.clicked.connect(self._copy)
        exports.addWidget(self.copy)
        self.save = QPushButton("Save text…")
        self.save.clicked.connect(self._save)
        exports.addWidget(self.save)
        self.summary = QPushButton("Summarize")
        self.summary.clicked.connect(self._summarize)
        exports.addWidget(self.summary)
        self.show_text = QPushButton("View extracted text")
        self.show_text.clicked.connect(self._toggle_text)
        exports.addWidget(self.show_text)
        layout.addLayout(exports)

        vision_controls = QHBoxLayout()
        self.local = QPushButton("Local vision setup…")
        self.local.clicked.connect(self._configure_local)
        vision_controls.addWidget(self.local)
        self.cloud_config = QPushButton("Cloud vision setup…")
        self.cloud_config.clicked.connect(self._configure_cloud)
        vision_controls.addWidget(self.cloud_config)
        self.cloud = QPushButton("Review cloud upload…")
        self.cloud.clicked.connect(self._cloud)
        vision_controls.addWidget(self.cloud)
        layout.addLayout(vision_controls)

        controls = QHBoxLayout()
        self.cancel = QPushButton("Cancel")
        self.cancel.clicked.connect(self._cancel_request)
        controls.addWidget(self.cancel)
        controls.addStretch()
        back = QPushButton("Back to chat")
        back.clicked.connect(self.back_requested.emit)
        controls.addWidget(back)
        layout.addLayout(controls)
        self._controls()

    @property
    def busy(self) -> bool:
        return self.worker is not None or self._capture is not None

    def begin(self, mode: Mode) -> None:
        self.clear()
        self.mode = mode
        self.status.setText(
            "Choose a window or display for one frame, or open a screenshot. "
            "You can crop the preview before processing."
        )
        self._controls()
        self.capture.setFocus()

    def _controls(self) -> None:
        available = not self.busy
        image = self._image is not None
        visual = self.mode == "visual"
        for button in (self.capture, self.choose, self.paste, self.language, self.local, self.cloud_config):
            button.setEnabled(available)
        self.preview.setVisible(image)
        self.language.setVisible(image)
        self.extract.setVisible(image)
        self.extract.setEnabled(available)
        self.extract.setText(
            "Summarize area" if self.mode == "summarize" else "Explain visible text" if visual else "Extract text",
        )
        for button in (self.local, self.cloud_config):
            button.setVisible(visual)
        self.analyze.setVisible(image and visual and self._local_config() is not None)
        self.cloud.setVisible(image and visual and self._cloud_config() is not None)
        self.analyze.setEnabled(available)
        self.cloud.setEnabled(available)
        self.output.setVisible(bool(self._text or self._answer))
        for button in (self.copy, self.save):
            button.setVisible(bool(self._text))
            button.setEnabled(available)
        self.summary.setVisible(bool(self._text) and not self._answer)
        self.summary.setEnabled(available)
        self.show_text.setVisible(bool(self._text and self._answer))
        self.cancel.setEnabled(self.busy or image or bool(self._text or self._answer))

    def _local_config(self) -> LocalVision | None:
        model = str(self.settings.value("screen/local_model", ""))
        projector = str(self.settings.value("screen/local_projector", ""))
        if model and projector:
            config = LocalVision(Path(model), Path(projector))
            if config.available():
                return config
        return None

    def _cloud_config(self) -> CloudConfig | None:
        provider = str(self.settings.value("screen/cloud_provider", ""))
        model = str(self.settings.value("screen/cloud_model", ""))
        try:
            return CloudConfig(CloudProvider[provider], model) if provider and model else None
        except (KeyError, ValueError):
            return None

    def _configure_local(self) -> None:
        model, _ = QFileDialog.getOpenFileName(self, "Choose the LLaVA 1.5 GGUF model", "", "Models (*.gguf)")
        if not model:
            return
        projector, _ = QFileDialog.getOpenFileName(self, "Choose the matching multimodal projector", "", "Models (*.gguf)")
        if not projector:
            return
        config = LocalVision(Path(model), Path(projector))
        if not config.available():
            self.status.setText("Install the optional local vision runtime and choose two valid GGUF files.")
            return
        self.settings.setValue("screen/local_model", model)
        self.settings.setValue("screen/local_projector", projector)
        self.status.setText("Local vision configured. The model and projector must match.")
        self._controls()

    def _configure_cloud(self) -> None:
        providers = {provider.label: provider for provider in CloudProvider}
        label, approved = QInputDialog.getItem(self, "Cloud vision", "Provider", list(providers), editable=False)
        if not approved:
            return
        model, approved = QInputDialog.getText(self, "Cloud vision", "Image-capable model ID")
        if not approved:
            return
        try:
            config = CloudConfig(providers[label], model.strip())
        except ValueError as error:
            self.status.setText(str(error))
            return
        self.settings.setValue("screen/cloud_provider", config.provider.name)
        self.settings.setValue("screen/cloud_model", config.model)
        self.status.setText("Cloud vision configured. Save the provider key in Integrations. Each upload requires approval.")
        self._controls()

    def _pick(self) -> None:
        if self.busy:
            return
        self.clear()
        generation = self._generation
        panel = self.window()
        for widget in (panel, panel.parentWidget()):
            if widget is not None and widget.isWindow():
                self._masked.append((widget, widget.windowOpacity()))
                widget.setWindowOpacity(0)
        try:
            self._capture = start_capture(int(panel.winId()), lambda image, error: self.native_ready.emit(
                generation, image, error,
            ))
        except (ScreenError, OSError, ImportError, RuntimeError, AttributeError, TypeError) as error:
            self._end_capture()
            detail = str(error) if isinstance(error, ScreenError) else "Screen access is unavailable. Open an image instead."
            self.status.setText(detail)
        else:
            self._expiry.start()
        self._controls()

    def _end_capture(self) -> None:
        if self._capture is not None:
            self._capture.cancel()
            self._capture = None
        for widget, opacity in self._masked:
            widget.setWindowOpacity(opacity)
        self._masked.clear()

    @Slot(int, object, str)
    def _captured(self, generation: int, image: Image.Image | None, error: str) -> None:
        if generation != self._generation or self._capture is None:
            if image is not None:
                image.close()
            return
        self._end_capture()
        self._expiry.stop()
        if image is not None:
            try:
                validate_capture(image)
            except ScreenError as rejected:
                image.close()
                self.status.setText(str(rejected))
            else:
                self._adopt(image)
        else:
            self.status.setText(error)
        self._controls()
        self.job_finished.emit()

    def _choose(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Choose a screenshot", "", "Images (*.png *.jpg *.jpeg *.tif *.tiff *.bmp *.webp)")
        if path:
            self.clear()
            self._start(lambda _cancelled: open_image(Path(path)), "Reading screenshot…", self._image_result)

    def _paste(self) -> None:
        self.clear()
        exclusions = _app_ids(str(self.settings.value(_EXCLUDED, "")))

        def load(_cancelled: Cancelled) -> Image.Image:
            item = read_current(exclusions, image_only=True, explicit=True)
            return open_image(BytesIO(item.data))

        self._start(load, "Reading pasted image…", self._image_result)

    def _start(self, job: Callable[[Cancelled], object], status: str, complete: Callable[[object], None]) -> None:
        if self.worker is not None:
            return
        generation = self._generation
        self.status.setText(status)
        worker = ScreenJob(job, self)
        self.worker = worker

        def show(result: object, error: str) -> None:
            if generation == self._generation and not worker.isInterruptionRequested():
                if error:
                    self.status.setText(error)
                else:
                    complete(result)
            elif isinstance(result, Image.Image):
                result.close()

        worker.completed.connect(show, Qt.ConnectionType.QueuedConnection)
        worker.finished.connect(self._worker_finished)
        worker.finished.connect(worker.deleteLater)
        worker.start()
        self._controls()

    @Slot()
    def _worker_finished(self) -> None:
        self.worker = None
        if self._analyze_text_after_ocr:
            self._analyze_text_after_ocr = False
            self._summarize()
        self._controls()
        self.job_finished.emit()

    def _image_result(self, result: object) -> None:
        if isinstance(result, Image.Image):
            self._adopt(result)

    def _adopt(self, image: Image.Image) -> None:
        self._image = image
        self.preview.set_image(image)
        detail = ""
        if self.mode == "visual" and self._local_config() is None:
            detail = " Local vision is unavailable until a compatible model is configured."
        self.status.setText("Drag to select an area, or use the whole preview." + detail)
        self._expiry.start()
        self._controls()
        self.preview.setFocus()

    def _extract(self) -> None:
        if self._image is None or self.busy:
            return
        language = str(self.language.currentData())
        crop = self._take_crop()

        def ocr(cancelled: Cancelled) -> tuple[str, bool]:
            with crop:
                return recognize(crop, language, cancelled)

        self._start(ocr, "Reading text on-device…", self._ocr_result)

    def _take_crop(self) -> Image.Image:
        assert self._image is not None
        crop = self._image.crop(crop_box(self._image.size, self.preview.region))
        self._clear_image()
        return crop

    def _ocr_result(self, result: object) -> None:
        assert isinstance(result, tuple)
        self._text, truncated = result
        self.output.setPlainText(self._text)
        if not self._text:
            self.status.setText("No readable text found.")
        else:
            self.status.setText("Extracted text (shortened)." if truncated else "Extracted text")
            self._expiry.start()
            self._analyze_text_after_ocr = self.mode in {"summarize", "visual"}

    def _summarize(self) -> None:
        if not self._text or self.busy:
            return
        text = self._text
        self._expiry.start()
        explain = self.mode == "visual"
        self._start(
            lambda cancelled: summarize(text, cancelled, explain=explain),
            "Explaining text on-device…" if explain else "Summarizing on-device…", self._summary_result,
        )

    def _summary_result(self, result: object) -> None:
        label = "Based on extracted text"
        if len(self._text.encode("utf-16-le")) > MAX_SELECTION_UNITS * 2:
            label = "Based on the first 4,000 units of extracted text"
        self._show_answer(str(result), label)

    def _visual(self) -> None:
        config = self._local_config()
        if config is None or self._image is None or self.busy:
            return
        crop = self._take_crop()

        def infer(cancelled: Cancelled) -> str:
            with crop:
                return config.answer(crop, cancelled)

        self._start(infer, "Analyzing the image on-device…", lambda result: self._show_answer(str(result), "Local visual analysis"))

    def _cloud(self) -> None:
        config = self._cloud_config()
        if config is None or self._image is None or self.busy:
            return
        generation = self._generation
        try:
            with self._image.crop(crop_box(self._image.size, self.preview.region)) as crop:
                encoded = vision_image(crop)
        except ScreenError as error:
            self.status.setText(str(error))
            return
        preview = QPixmap()
        if not preview.loadFromData(encoded):
            self.status.setText("The upload preview could not be generated.")
            return
        confirmation = QMessageBox(self)
        confirmation.setWindowTitle("Send this screenshot crop?")
        confirmation.setTextFormat(Qt.TextFormat.PlainText)
        confirmation.setText(
            f"Send this image to {config.provider.label} ({config.model}) to explain it? "
            "The provider may retain the image under its terms and charge for the request."
        )
        confirmation.setIconPixmap(preview.scaled(280, 170, Qt.AspectRatioMode.KeepAspectRatio))
        confirmation.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        confirmation.setDefaultButton(QMessageBox.StandardButton.No)
        decision = confirmation.exec()
        confirmation.deleteLater()
        if decision != QMessageBox.StandardButton.Yes or generation != self._generation:
            return
        upload = ApprovedImageRequest(config, encoded)
        self._clear_image()
        self._start(upload.send, f"Sending the approved crop to {config.provider.label}…",
                    lambda result: self._show_answer(str(result), f"{config.provider.label} visual analysis"))

    def _show_answer(self, answer: str, label: str) -> None:
        self._answer = answer
        self._showing_text = False
        self.output.setPlainText(answer)
        self.status.setText(label)
        self._expiry.start()

    def _toggle_text(self) -> None:
        self._showing_text = not self._showing_text
        self.output.setPlainText(self._text if self._showing_text else self._answer)
        self.show_text.setText("View answer" if self._showing_text else "View extracted text")

    def _copy(self) -> None:
        if self._text:
            QGuiApplication.clipboard().setText(self._text)
            self.status.setText("Extracted text copied.")

    def _save(self) -> None:
        if not self._text:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save extracted text", "extracted-text.txt", "Text (*.txt)")
        if not path or not self._text:
            return
        file = QSaveFile(path)
        file.setDirectWriteFallback(False)
        data = self._text.encode("utf-8")
        if not file.open(QIODevice.OpenModeFlag.WriteOnly) or file.write(data) != len(data) or not file.commit():
            file.cancelWriting()
            self.status.setText("Could not save extracted text.")
        else:
            self.status.setText("Extracted text saved.")

    def _clear_image(self) -> None:
        if self._image is not None:
            self._image.close()
            self._image = None
        self.preview.set_image(None)
        self._expiry.stop()

    def clear(self) -> None:
        self._generation += 1
        self._end_capture()
        if self.worker is not None:
            self.worker.requestInterruption()
        self._clear_image()
        self._text = self._answer = ""
        self._analyze_text_after_ocr = False
        self.output.clear()
        self._showing_text = False
        self.show_text.setText("View extracted text")
        self._controls()

    def _expire(self) -> None:
        self.clear()
        self.status.setText("Screenshot session expired. Choose a source to start again.")

    def _cancel_request(self) -> None:
        self.clear()
        self.status.setText("Screenshot session cleared.")
