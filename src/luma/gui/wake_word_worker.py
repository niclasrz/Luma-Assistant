import logging

from PySide6.QtCore import QThread, Signal

from luma.audio.microphone import MicrophoneStalled
from luma.audio.wake_word import listen_for_wake_word


class WakeWordWorker(QThread):
    """Listen for the wake word in a background worker."""

    wake_word_detected = Signal()
    audio_ready = Signal(object)
    command_timed_out = Signal()
    stalled = Signal()
    error_occurred = Signal(str)

    def __init__(self, microphone_name: str | None = None):
        super().__init__()
        self.microphone_name = microphone_name

    def run(self) -> None:
        try:
            listen_for_wake_word(
                device_name=self.microphone_name,
                stop_requested=self.isInterruptionRequested,
                capture=self.audio_ready.emit,
                detected=self.wake_word_detected.emit,
            )

        except TimeoutError:
            self.command_timed_out.emit()

        except InterruptedError:
            return

        except MicrophoneStalled:
            logging.getLogger(__name__).info("The microphone stopped sending audio; wake listening will restart")
            self.stalled.emit()

        except Exception as error:
            logging.getLogger(__name__).debug("Wake-word listener failed", exc_info=True)
            self.error_occurred.emit(str(error))
