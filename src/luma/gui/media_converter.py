"""Audio and video conversion controls for the command center."""

import logging
from pathlib import Path

from PySide6.QtCore import QStandardPaths, Qt, QThread, Signal
from PySide6.QtGui import QShowEvent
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

from luma.converter.images import ConversionError
from luma.converter.media import (
    INPUT_FORMATS,
    MediaFormat,
    MediaOptions,
    convert_media,
    ffmpeg_path,
    supported_formats,
)


class MediaWorker(QThread):
    formats = Signal(object)
    progress = Signal(int)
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
            result = convert_media(
                executable, source, folder, options,
                on_progress=self.progress.emit, stop_requested=self.isInterruptionRequested,
            )
            self.result.emit(
                f"Saved {result.output.name}. {result.source_bytes:,} → {result.output_bytes:,} bytes."
            )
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

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.worker: MediaWorker | None = None
        self._checked = False
        layout = QVBoxLayout(self)
        note = QLabel("Convert the first audio or video track using FFmpeg installed on this computer.")
        note.setWordWrap(True)
        layout.addWidget(note)
        form = QFormLayout()
        self.source = QLineEdit()
        self.folder = QLineEdit(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation))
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
        extensions = " ".join(f"*{ext}" for ext in INPUT_FORMATS)
        name, _ = QFileDialog.getOpenFileName(self, "Choose audio or video", self.source.text(), f"Media ({extensions})")
        if name:
            self.source.setText(name)

    def _choose_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Choose output folder", self.folder.text())
        if folder:
            self.folder.setText(folder)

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
        self.status.setText("Converting…")
        self._launch(MediaWorker(self, request))

    def _launch(self, worker: MediaWorker) -> None:
        self.worker = worker
        self.convert.setEnabled(False)
        self.rescan.setEnabled(False)
        self.stop.setEnabled(worker.request is not None)
        self.progress.show()
        worker.progress.connect(self._on_progress)
        worker.result.connect(self.status.setText)
        worker.completed.connect(self.task_completed)
        worker.finished.connect(self._finished)
        worker.finished.connect(worker.deleteLater)
        if worker.request is not None:
            self.conversion_progress.emit(0, 0)
        worker.start()

    def _on_progress(self, seconds: int) -> None:
        self.status.setText(f"Encoded {seconds:,} seconds…")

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
