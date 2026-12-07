"""Coordinate the microphone workers and orderly shutdown.

Alle Methoden dieser QObject-Klasse werden im GUI-Thread aufgerufen. Die
Worker senden ausschliesslich Qt-Signale; sie greifen nie direkt auf Widgets zu.
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QObject, Qt, QTimer, Signal, Slot

from luma.audio.permissions import microphone_permission
from luma.audio.speech_to_text import TRANSCRIPTION_LANGUAGE_KEY
from luma.core.presentation import ResultCard
from luma.gui.voice_worker import VoiceWorker
from luma.gui.wake_word_worker import WakeWordWorker
from luma.knowledge import Citation
from luma.paths import application_settings

# A stalled input device (sleep, wake or a disconnected headset) restarts the
# wake-word listener after a growing pause instead of disabling it.
WAKE_RESTART_MS = (1_000, 2_000, 5_000, 10_000, 30_000, 60_000)


class WorkerManager(QObject):
    """Own the active voice and wake-word worker references."""

    files_ready = Signal(object)
    file_opened = Signal(object, object)
    tool_requested = Signal(str)
    selection_ready = Signal(object, str)
    wake_detected = Signal()
    wake_capture_ended = Signal()
    listening_started = Signal()
    # Luma opened the microphone itself, briefly, for the answer to a question it asked.
    answer_listening = Signal()
    answer_ended = Signal()
    processing_started = Signal()
    transcript_ready = Signal(str)
    progress = Signal(str, int)
    result_ready = Signal(str)
    voice_cancelled = Signal()
    voice_error = Signal(str)
    wake_word_error = Signal(str)
    shutdown_finished = Signal()
    _microphone_permission_resolved = Signal(bool)

    def __init__(
        self,
        microphone_name: str | None = None,
        wake_word_enabled: bool = False,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.voice_worker: VoiceWorker | None = None
        self.wake_word_worker: WakeWordWorker | None = None
        self.result_citation: Citation | None = None
        self.result_card: ResultCard | None = None
        self.public_preview = False
        self.microphone_name = microphone_name
        self.wake_word_enabled = wake_word_enabled
        self._shutting_down = False
        self._shutdown_emitted = False
        self._pending_voice_start = False
        self._pending_push_to_talk = False
        self.play_listening_cue: Callable[[], bool] | None = None
        self.enable_wake_cue: Callable[[], bool] | None = None
        self._cue_timer = QTimer(self)
        self._cue_timer.setSingleShot(True)
        self._cue_timer.timeout.connect(self._start_after_cue)
        self._pending_answer: tuple[Callable[[str], bool], str | None] | None = None
        self._voice_cancelled = False
        self._wake_capturing = False
        self._wake_failed = False
        self._wake_stopping = False
        self._wake_stalled = False
        self._wake_stalls = 0
        self._wake_restart = QTimer(self)
        self._wake_restart.setSingleShot(True)
        self._wake_restart.timeout.connect(self._start_wake_worker)
        self._microphone_permission_pending = False
        self.selection_context = None
        self._wake_audio = None
        self._microphone_permission_resolved.connect(
            self._on_microphone_permission, Qt.ConnectionType.QueuedConnection,
        )

    def activate(self) -> None:
        """Called once after the main window is displayed."""
        if self.wake_word_enabled:
            self._start_wake_worker()

    def start_voice(self, *, push_to_talk: bool = False) -> None:
        """Request a recording; wait for wake-word listening to stop if needed."""
        listening = self.listening_for_answer()
        if self._shutting_down or (self.voice_worker is not None and not listening):
            return
        if self._pending_voice_start:
            return
        self._pending_answer = None
        self._pending_voice_start = True
        self._pending_push_to_talk = push_to_talk
        if listening:
            # A request of the user's own replaces listening for an answer; it starts once that stops.
            self.stop_answer()
            return
        if self.wake_word_worker is not None:
            self._request_stop_wake()
            return
        self._launch_pending_voice()

    def release_voice(self) -> None:
        if self._pending_voice_start and self._pending_push_to_talk:
            self._pending_voice_start = False
            self._pending_push_to_talk = False
            self._start_wake_worker()
        elif self.voice_worker is not None:
            self.voice_worker.finish_recording()

    def cancel_voice(self) -> None:
        if self._shutting_down:
            return
        if self.listening_for_answer():
            self.stop_answer()
            return
        if self.voice_worker is not None and not self._voice_cancelled:
            self._voice_cancelled = True
            self.voice_worker.requestInterruption()
        elif self._pending_voice_start or (self._wake_capturing and not self._wake_stopping):
            self._pending_voice_start = False
            self._pending_push_to_talk = False
            self._cue_timer.stop()
            self._request_stop_wake()
            self._start_wake_worker()
        else:
            return
        self.voice_cancelled.emit()

    def listen_for_answer(self, accept: Callable[[str], bool], *, clarification_token: str | None = None) -> None:
        """Listen once, for a few seconds, for a spoken answer to the question Luma just asked.

        Only a reply `accept` approves is carried out. Listening starts after the current request.
        """
        if self._shutting_down or self.selection_context is not None or self._pending_voice_start:
            return
        self._pending_answer = (accept, clarification_token)
        if self.voice_worker is not None:
            return
        if self.wake_word_worker is not None:
            self._request_stop_wake()
            return
        self._launch_answer()

    def listening_for_answer(self) -> bool:
        worker = self.voice_worker
        return (worker is not None and worker.answer is not None and not worker.answered
                and not self._voice_cancelled)

    def stop_answer(self, clarification_token: str | None = None) -> None:
        """Stop listening for an answer, unless one was already heard."""
        if clarification_token is None or self._pending_answer and self._pending_answer[1] == clarification_token:
            self._pending_answer = None
        worker = self.voice_worker
        if (worker is None or not self.listening_for_answer()
                or clarification_token is not None and worker.clarification_token != clarification_token):
            return
        self._voice_cancelled = True
        worker.requestInterruption()
        self.answer_ended.emit()

    def set_selection_context(self, context):
        previous = self.selection_context
        self.selection_context = context
        if context is not None:
            self.stop_answer()
        if previous is not None and previous is not context:
            self._pending_voice_start = False
            if self.voice_worker is not None and self.voice_worker.selection_context is previous:
                self.voice_worker.requestInterruption()
        if context is not None:
            self._request_stop_wake()
        elif not self._pending_voice_start:
            self._start_wake_worker()

    def set_wake_word_enabled(self, enabled: bool) -> None:
        if self._shutting_down:
            return
        self.wake_word_enabled = enabled
        if not enabled:
            self._wake_restart.stop()
            self._request_stop_wake()
            return
        self._wake_failed = False  # bewusste Reaktivierung erlaubt Retry
        if self.voice_worker is None and not self._pending_voice_start:
            self._start_wake_worker()

    def set_microphone(self, name: str | None) -> None:
        """Apply the new device selection when the next worker starts."""
        if self._shutting_down or name == self.microphone_name:
            return
        self.microphone_name = name
        self._wake_failed = False  # A new device permits another wake-word attempt.
        if self.wake_word_worker is not None:
            self._request_stop_wake()
            # The finished signal restarts listening with the new device.
        elif self.voice_worker is None and self.wake_word_enabled:
            self._start_wake_worker()

    def request_shutdown(self) -> None:
        """Request cancellation without blocking the GUI event loop."""
        if self._shutting_down:
            return
        self._shutting_down = True
        self._pending_voice_start = False
        self._pending_answer = None
        self._wake_restart.stop()
        self._cue_timer.stop()
        self._request_stop_wake()
        if self.voice_worker is not None:
            self.voice_worker.requestInterruption()
        self._finish_shutdown_if_possible()

    def _request_stop_wake(self) -> None:
        if self._wake_audio is not None:
            self._wake_audio = None
            self._pending_voice_start = False
        worker = self.wake_word_worker
        if worker is not None:
            self._wake_stopping = True
            worker.requestInterruption()

    def _launch_pending_voice(self) -> None:
        if self._shutting_down or not self._pending_voice_start:
            return
        if self.voice_worker is not None or self.wake_word_worker is not None:
            return
        if self._wake_audio is None and not self._can_record():
            return

        if self._cue_timer.isActive():
            return
        if (self._wake_audio is None and not self._pending_push_to_talk
                and self.play_listening_cue is not None and self.play_listening_cue()):
            self._cue_timer.start(260)
            return
        self._start_after_cue()

    @Slot()
    def _start_after_cue(self) -> None:
        if self._shutting_down or not self._pending_voice_start:
            return
        self._pending_voice_start = False
        wake_capture = self._wake_audio is not None
        worker = VoiceWorker(
            microphone_name=self.microphone_name, selection_context=self.selection_context,
            audio=self._wake_audio, push_to_talk=self._pending_push_to_talk, language=self._language(),
        )
        self._wake_audio = None
        self._pending_push_to_talk = False
        if not wake_capture:
            self.listening_started.emit()
        self._start(worker)

    def _launch_answer(self) -> None:
        pending, self._pending_answer = self._pending_answer, None
        if pending is None or self._shutting_down or self._pending_voice_start:
            return
        if self.voice_worker is not None or self.wake_word_worker is not None or not self._can_record():
            return
        accept, token = pending
        worker = VoiceWorker(
            microphone_name=self.microphone_name, language=self._language(), answer=accept, clarification_token=token,
        ) if token is not None else VoiceWorker(
            microphone_name=self.microphone_name, language=self._language(), answer=accept,
        )
        worker.answer_ended.connect(self._on_answer_ended)
        self._start(worker)
        self.answer_listening.emit()

    @staticmethod
    def _language() -> str | None:
        language = application_settings().value(TRANSCRIPTION_LANGUAGE_KEY)
        return language if isinstance(language, str) and language in {"de", "en"} else None

    def _start(self, worker: VoiceWorker) -> None:
        # Qt ownership keeps deletion on this thread through deleteLater. A
        # Python-owned thread object could be freed by the garbage collector
        # on any thread while Qt still delivers its queued events.
        worker.setParent(self)
        self._voice_cancelled = False
        worker.file_opened.connect(self._on_file_opened)
        worker.tool_requested.connect(self._on_tool_requested)
        worker.selection_ready.connect(self._on_selection_ready)
        worker.files_ready.connect(self._on_files_ready)
        worker.processing_started.connect(self._on_processing_started)
        worker.transcript_ready.connect(self._on_transcript_ready)
        worker.progress.connect(self._on_progress)
        worker.result_ready.connect(self._on_result_ready)
        worker.error_occurred.connect(self._on_voice_error)
        worker.finished.connect(self._on_voice_finished)
        worker.finished.connect(worker.deleteLater)
        self.voice_worker = worker  # Store the worker reference before it can finish.
        worker.start()

    def _start_wake_worker(self) -> None:
        if (self._shutting_down or not self.wake_word_enabled or self._wake_failed
                or self.selection_context is not None):
            return
        if self.voice_worker is not None or self._pending_voice_start:
            return
        if self.wake_word_worker is not None:
            return  # A finished worker still counts until its signal is handled.
        if not self._can_record():
            return

        self._wake_restart.stop()
        audible = self.enable_wake_cue is not None and self.enable_wake_cue()
        worker = WakeWordWorker(microphone_name=self.microphone_name, audible_wake=True) if audible else WakeWordWorker(
            microphone_name=self.microphone_name,
        )
        worker.setParent(self)
        worker.wake_word_detected.connect(self._on_wake_detected)
        worker.audio_ready.connect(self._on_wake_audio)
        worker.command_timed_out.connect(self._on_wake_command_timeout)
        worker.stalled.connect(self._on_wake_stalled)
        worker.error_occurred.connect(self._on_wake_error)
        worker.finished.connect(self._on_wake_finished)
        worker.finished.connect(worker.deleteLater)
        self.wake_word_worker = worker
        self._wake_stopping = False
        self._wake_stalled = False
        worker.start()

    def _can_record(self) -> bool:
        if self._microphone_permission_pending:
            return False
        allowed = microphone_permission(self._deliver_microphone_permission)
        if allowed is None:
            self._microphone_permission_pending = True
        elif not allowed:
            self._report_microphone_denied()
        return allowed is True

    def _deliver_microphone_permission(self, allowed: bool) -> None:
        if not self._shutting_down:
            self._microphone_permission_resolved.emit(allowed)

    @Slot(bool)
    def _on_microphone_permission(self, allowed: bool) -> None:
        self._microphone_permission_pending = False
        if self._shutting_down:
            return
        if not allowed:
            self._report_microphone_denied()
        elif self._pending_voice_start:
            self._launch_pending_voice()
        else:
            self._start_wake_worker()

    def _report_microphone_denied(self) -> None:
        message = "Allow Luma Assistant in System Settings > Privacy & Security > Microphone to use voice."
        if self._pending_voice_start:
            self._pending_voice_start = False
            self.voice_error.emit(message)
        elif self.wake_word_enabled and self.selection_context is None:
            self._wake_failed = True
            self.wake_word_error.emit(message)

    def _receiving_voice_result(self) -> bool:
        return not self._shutting_down and not self._voice_cancelled and self.sender() is self.voice_worker

    @Slot(str)
    def _on_tool_requested(self, tool: str) -> None:
        if self._receiving_voice_result():
            self.tool_requested.emit(tool)

    @Slot(object, object)
    def _on_file_opened(self, search, path):
        if self._receiving_voice_result():
            self.file_opened.emit(search, path)

    @Slot(object, str)
    def _on_selection_ready(self, context, transcript):
        if context is self.selection_context and self._receiving_voice_result():
            self.selection_ready.emit(context, transcript)

    @Slot(object)
    def _on_files_ready(self, paths):
        if self._receiving_voice_result():
            self.files_ready.emit(paths)

    @Slot()
    def _on_processing_started(self) -> None:
        if self._receiving_voice_result():
            self.processing_started.emit()

    @Slot(str)
    def _on_transcript_ready(self, transcript: str) -> None:
        if self._receiving_voice_result():
            self.transcript_ready.emit(transcript)

    @Slot(str, int)
    def _on_progress(self, stage: str, count: int) -> None:
        if self._receiving_voice_result():
            self.progress.emit(stage, count)

    @Slot(str)
    def _on_result_ready(self, result: str) -> None:
        if self._receiving_voice_result():
            self.result_citation = getattr(self.voice_worker, "citation", None)
            self.result_card = getattr(self.voice_worker, "result_card", None)
            self.public_preview = getattr(self.voice_worker, "public_preview", False)
            self.result_ready.emit(result)

    @Slot()
    def _on_answer_ended(self) -> None:
        if self._receiving_voice_result():
            self.answer_ended.emit()

    @Slot(str)
    def _on_voice_error(self, error: str) -> None:
        if self._receiving_voice_result():
            self.voice_error.emit(error)

    @Slot()
    def _on_voice_finished(self) -> None:
        if self.sender() is not self.voice_worker:
            return
        self.voice_worker = None
        self.result_citation = None
        self.result_card = None
        self.public_preview = False
        if self._shutting_down:
            self._finish_shutdown_if_possible()
        elif self._pending_voice_start:
            self._launch_pending_voice()
        elif self._pending_answer is not None:
            self._launch_answer()
        elif self.wake_word_enabled:
            self._start_wake_worker()

    def wake_cue_allowed(self) -> bool:
        from time import monotonic

        worker = self.wake_word_worker
        return bool(worker is not None and worker.audible_wake and monotonic() - worker.detected_at < 0.08)

    @Slot()
    def _on_wake_detected(self) -> None:
        if self._shutting_down or not self.wake_word_enabled or self._wake_stopping:
            return
        if self.sender() is not self.wake_word_worker:
            return
        self._wake_stalls = 0
        self._wake_capturing = True
        self.wake_detected.emit()
        self.listening_started.emit()

    @Slot(object)
    def _on_wake_audio(self, audio):
        if (self.sender() is self.wake_word_worker and not self._shutting_down
                and not self._wake_stopping and self.wake_word_enabled and self.selection_context is None):
            self._wake_audio = audio
            self._pending_voice_start = True
            self._pending_push_to_talk = False

    @Slot()
    def _on_wake_command_timeout(self):
        if self.sender() is self.wake_word_worker and not self._shutting_down and not self._wake_stopping:
            self.wake_word_error.emit("No command detected after the wake word.")

    @Slot()
    def _on_wake_stalled(self) -> None:
        if self.sender() is self.wake_word_worker and not self._shutting_down and not self._wake_stopping:
            self._wake_stalled = True

    @Slot(str)
    def _on_wake_error(self, error: str) -> None:
        if self.sender() is not self.wake_word_worker or self._shutting_down or self._wake_stopping:
            return
        self._wake_failed = True
        self.wake_word_error.emit(error)

    @Slot()
    def _on_wake_finished(self) -> None:
        if self.sender() is not self.wake_word_worker:
            return
        self.wake_word_worker = None
        was_capturing = self._wake_capturing
        self._wake_capturing = False
        if was_capturing:
            self.wake_capture_ended.emit()
        stalled, self._wake_stalled = self._wake_stalled, False
        if self._shutting_down:
            self._finish_shutdown_if_possible()
        elif self._pending_voice_start:
            self._launch_pending_voice()
        elif self._pending_answer is not None:
            self._launch_answer()
        elif stalled and self.wake_word_enabled:
            self._wake_restart.start(WAKE_RESTART_MS[min(self._wake_stalls, len(WAKE_RESTART_MS) - 1)])
            self._wake_stalls += 1
        elif self.wake_word_enabled:
            self._start_wake_worker()

    def _finish_shutdown_if_possible(self) -> None:
        if not self._shutting_down or self._shutdown_emitted:
            return
        if self.voice_worker is not None or self.wake_word_worker is not None:
            return
        self._shutdown_emitted = True
        self.shutdown_finished.emit()
