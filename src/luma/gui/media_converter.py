"""Audio and video conversion controls for the command center."""

import logging
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Qt, QThread, Signal, Slot
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QShowEvent, QStandardItemModel
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from luma.converter.detect import UnsupportedFile, detect, dialog_filter
from luma.converter.images import ConversionError
from luma.converter.media import (
    INPUT_FORMATS,
    MediaFormat,
    MediaOptions,
    convert_media,
    ffmpeg_path,
    media_duration,
    source_demuxer,
    supported_formats,
)
from luma.core.presentation import ResultCard
from luma.gui.converter import RevealButton, remember_folder, remembered_folder
from luma.paths import application_settings

FORMAT_KEY = "converter/media_format"
_REQUESTED = {"AAC": ".m4a", "OGG": ".opus"}


class MediaWorker(QThread):
    formats = Signal(object)
    progress = Signal(int)
    duration = Signal(float)
    saved = Signal(str, object)
    result = Signal(str)
    completed = Signal(bool)

    def __init__(
        self, parent: QWidget, request: tuple[Path, Path, MediaOptions] | None = None,
    ) -> None:
        super().__init__(parent)
        self.request = request

    def run(self) -> None:
        try:
            executable = ffmpeg_path()
            if self.request is None:
                self.formats.emit(supported_formats(executable))
                return
            source, folder, options = self.request
            demuxer = source_demuxer(source.absolute())
            if demuxer is not None and (length := media_duration(executable, source.absolute(), demuxer)):
                self.duration.emit(length)
            result = convert_media(
                executable, source, folder, options,
                on_progress=self.progress.emit, stop_requested=self.isInterruptionRequested,
            )
            self.result.emit(
                f"Saved {result.output}. {result.source_bytes:,} → {result.output_bytes:,} bytes."
            )
            self.saved.emit(str(result.output), result.output_bytes)
        except InterruptedError:
            self.result.emit("Media conversion cancelled.")
            return
        except ConversionError as error:
            self.result.emit(str(error))
        except OSError:
            self.result.emit("Could not read or write the file. Check the selected paths and available storage.")
        except Exception:
            logging.getLogger(__name__).exception("Media conversion failed")
            self.result.emit("Could not convert this file.")
        else:
            self.completed.emit(True)
            return
        if self.request is not None:
            self.completed.emit(False)


class MediaConverterPanel(QWidget):
    job_finished = Signal()
    task_completed = Signal(bool)
    conversion_progress = Signal(int, int)
    last_result_card: ResultCard | None = None

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.worker: MediaWorker | None = None
        self._checked = False
        self.router: Callable[[list[Path]], None] | None = None
        self.settings = application_settings()
        self._requested: str | None = None
        self._video_source: bool | None = None
        self._duration = 0.0
        self.setAcceptDrops(True)
        layout = QVBoxLayout(self)
        note = QLabel("Convert the first audio or video track using FFmpeg installed on this computer.")
        note.setWordWrap(True)
        layout.addWidget(note)
        form = QFormLayout()
        self.source = QLineEdit()
        self.source.setPlaceholderText("Drop an audio or video file here or choose Browse")
        self.source.returnPressed.connect(self._start)
        self.folder = QLineEdit(remembered_folder(self.settings))
        for label, field, slot in (
            ("Media file", self.source, self._choose_file), ("Output folder", self.folder, self._choose_folder),
        ):
            field.setAccessibleName(label)
            row = QHBoxLayout()
            row.addWidget(field)
            browse = QPushButton("Browse…")
            browse.setAccessibleName(f"Browse for {label.lower()}")
            browse.clicked.connect(slot)
            row.addWidget(browse)
            form.addRow(label, row)
        self.format = QComboBox()
        self.format.setAccessibleName("Media output format")
        self.format.currentIndexChanged.connect(self._format_changed)
        form.addRow("&Format", self.format)
        self.audio_bitrate = QSpinBox()
        self.audio_bitrate.setRange(32, 320)
        self.audio_bitrate.setValue(128)
        self.audio_bitrate.setSuffix(" kbps")
        form.addRow("Audio &bitrate", self.audio_bitrate)
        self.sample_rate = QComboBox()
        self.sample_rate.addItem("Source", 0)
        for rate in (22050, 32000, 44100, 48000):
            self.sample_rate.addItem(f"{rate:,} Hz", rate)
        form.addRow("&Sample rate", self.sample_rate)
        self.channels = QComboBox()
        for title, value in (("Source", 0), ("Mono", 1), ("Stereo", 2)):
            self.channels.addItem(title, value)
        form.addRow("&Channels", self.channels)
        self.video_bitrate = QSpinBox()
        self.video_bitrate.setRange(250, 20000)
        self.video_bitrate.setValue(1800)
        self.video_bitrate.setSuffix(" kbps")
        form.addRow("&Video bitrate", self.video_bitrate)
        self.resolution = QComboBox()
        self.resolution.addItem("Source", 0)
        for height in (480, 720, 1080, 1440, 2160):
            self.resolution.addItem(f"Up to {height}p", height)
        form.addRow("&Video height", self.resolution)
        layout.addLayout(form)

        row = QHBoxLayout()
        self.convert = QPushButton("Convert locally")
        self.convert.clicked.connect(self._start)
        row.addWidget(self.convert)
        self.stop = QPushButton("Cancel")
        self.stop.setEnabled(False)
        self.stop.clicked.connect(self.cancel)
        row.addWidget(self.stop)
        self.rescan = QPushButton("Check FFmpeg")
        self.rescan.clicked.connect(self._scan)
        row.addWidget(self.rescan)
        self.reveal = RevealButton()
        row.addWidget(self.reveal)
        layout.addLayout(row)

        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setAccessibleName("Media conversion progress")
        self.progress.hide()
        layout.addWidget(self.progress)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        layout.addStretch()
        self._format_changed()

    @property
    def busy(self) -> bool:
        return self.worker is not None

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if not self._checked:
            self._scan()

    def _choose_file(self) -> None:
        name, _ = QFileDialog.getOpenFileName(
            self, "Choose audio or video", self.source.text(), dialog_filter("Media", tuple(INPUT_FORMATS)),
        )
        if name:
            self._receive([Path(name)])

    def _receive(self, paths: list[Path]) -> None:
        if self.router is not None:
            self.router(paths)
        elif paths:
            self.set_source(paths[0])

    def set_source(self, path: Path) -> None:
        if self.busy:
            return
        self.source.setText(str(path))
        try:
            kind = detect(path)
        except UnsupportedFile:
            self._video_source = None
        else:
            self._video_source = kind.video if kind.category == "media" else None
        self.reveal.show_for(None)
        self._apply_compatibility()
        self.status.setText(f"{path.name} is ready." + ("" if self._video_source else " Video outputs need a video source."))
        self.convert.setFocus(Qt.FocusReason.OtherFocusReason)

    def request_format(self, name: str) -> bool:
        """Select an output named in a typed or spoken request once encoders are known."""
        self._requested = _REQUESTED.get(name, f".{name.casefold()}")
        return self._apply_request()

    def _apply_request(self) -> bool:
        if self._requested is None:
            return False
        for index in range(self.format.count()):
            fmt = self.format.itemData(index)
            if isinstance(fmt, MediaFormat) and fmt.extension == self._requested and self._compatible(fmt):
                self.format.setCurrentIndex(index)
                self._requested = None
                return True
        return False

    def _compatible(self, fmt: MediaFormat) -> bool:
        return not fmt.video_encoder or self._video_source is not False

    def _apply_compatibility(self) -> None:
        model = self.format.model()
        if not isinstance(model, QStandardItemModel):
            return
        view = self.format.view()
        if not isinstance(view, QListView):
            return
        for index in range(self.format.count()):
            fmt = self.format.itemData(index)
            item = model.item(index)
            if item is not None and isinstance(fmt, MediaFormat):
                compatible = self._compatible(fmt)
                item.setEnabled(compatible)
                # The themed list draws disabled rows like enabled ones, so hide them.
                view.setRowHidden(index, not compatible)
        current = self.format.currentData()
        if isinstance(current, MediaFormat) and not self._compatible(current):
            fallback = next(
                (index for index in range(self.format.count()) if model.item(index).isEnabled()), -1,
            )
            self.format.setCurrentIndex(fallback)
        self._apply_request()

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
        folder = QFileDialog.getExistingDirectory(self, "Choose output folder", self.folder.text())
        if folder:
            self.folder.setText(folder)
            remember_folder(Path(folder), self.settings)

    def _scan(self) -> None:
        if self.busy:
            return
        self._checked = True
        self.format.clear()
        self.status.setText("Checking installed FFmpeg encoders…")
        worker = MediaWorker(self)
        worker.formats.connect(self._show_formats)
        self._launch(worker)

    def _show_formats(self, formats: tuple[MediaFormat, ...]) -> None:
        for fmt in formats:
            self.format.addItem(fmt.label, fmt)
        saved = self.settings.value(FORMAT_KEY, "", type=str)
        index = self.format.findText(saved) if isinstance(saved, str) and saved else -1
        if index >= 0:
            self.format.setCurrentIndex(index)
        self._apply_compatibility()
        self.status.setText("" if formats else "The installed FFmpeg has no supported output encoders.")

    def _format_changed(self) -> None:
        fmt = self.format.currentData()
        self.convert.setEnabled(isinstance(fmt, MediaFormat) and not self.busy)
        self.audio_bitrate.setEnabled(isinstance(fmt, MediaFormat) and fmt.audio_encoder not in {"pcm_s16le", "flac"})
        video = isinstance(fmt, MediaFormat) and bool(fmt.video_encoder)
        self.video_bitrate.setEnabled(video)
        self.resolution.setEnabled(video)

    def _start(self) -> None:
        if self.busy:
            return
        fmt = self.format.currentData()
        if not isinstance(fmt, MediaFormat) or not self.source.text().strip() or not self.folder.text().strip():
            self.status.setText("Choose a media file, output format and folder.")
            return
        options = MediaOptions(
            fmt, self.audio_bitrate.value(), int(self.sample_rate.currentData()), int(self.channels.currentData()),
            self.video_bitrate.value(), int(self.resolution.currentData()),
        )
        request = Path(self.source.text()).expanduser(), Path(self.folder.text()).expanduser(), options
        if request[1].exists() and not request[1].is_dir():
            self.status.setText("The output folder is a file. Choose Browse to pick a folder.")
            return
        try:
            request[1].mkdir(parents=True, exist_ok=True)
        except OSError:
            self.status.setText("Luma cannot create the output folder. Choose Browse to pick another folder.")
            return
        self.settings.setValue(FORMAT_KEY, fmt.label)
        self.reveal.show_for(None)
        self._duration = 0.0
        self.progress.setRange(0, 0)
        self.status.setText("Converting…")
        self._launch(MediaWorker(self, request))

    def _launch(self, worker: MediaWorker) -> None:
        self.worker = worker
        self.convert.setEnabled(False)
        self.rescan.setEnabled(False)
        self.stop.setEnabled(worker.request is not None)
        self.progress.show()
        worker.progress.connect(self._on_progress)
        worker.duration.connect(self._on_duration)
        self.last_result_card = None
        worker.saved.connect(self._on_saved)
        worker.result.connect(self.status.setText)
        worker.completed.connect(self.task_completed)
        worker.finished.connect(self._finished)
        worker.finished.connect(worker.deleteLater)
        if worker.request is not None:
            self.conversion_progress.emit(0, 0)
        worker.start()

    def _on_duration(self, seconds: float) -> None:
        self._duration = seconds
        self.progress.setRange(0, 1000)
        self.progress.setValue(0)

    def _on_progress(self, seconds: int) -> None:
        if self._duration:
            share = min(1.0, seconds / self._duration)
            self.progress.setValue(round(share * 1000))
            self.conversion_progress.emit(round(share * 100), 100)
            self.status.setText(f"Converting… {share:.0%} ({seconds:,} of {round(self._duration):,} seconds)")
        else:
            self.status.setText(f"Encoded {seconds:,} seconds…")

    @Slot(str, object)
    def _on_saved(self, path: str, output_bytes: int) -> None:
        output = Path(path)
        self.last_result_card = ResultCard("Conversion complete", (
            f"{output.suffix.removeprefix('.').upper()} · {output_bytes:,} bytes written",
        ))
        self.reveal.show_for(output)
        remember_folder(output.parent, self.settings)

    def cancel(self) -> None:
        if self.worker is not None and self.worker.request is not None:
            self.worker.requestInterruption()
            self.stop.setEnabled(False)
            self.status.setText("Cancelling…")

    def _finished(self) -> None:
        self.worker = None
        self.stop.setEnabled(False)
        self.progress.hide()
        self.rescan.setEnabled(True)
        self._format_changed()
        self.job_finished.emit()
