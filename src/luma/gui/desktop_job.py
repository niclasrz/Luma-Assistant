"""Run a brief user-triggered desktop action off the UI thread."""

from collections.abc import Callable

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import QWidget

from luma.diagnostics import DiagnosticsError
from luma.window_management import WindowError, WindowPermissionError


class DesktopJob(QThread):
    completed = Signal(str, str)

    def __init__(self, operation: Callable[[Callable[[], bool]], str], parent: QWidget) -> None:
        super().__init__(parent)
        self.operation = operation

    def run(self) -> None:
        try:
            result = self.operation(self.isInterruptionRequested)
        except InterruptedError:
            return
        except WindowPermissionError as error:
            self.completed.emit(str(error), "accessibility")
        except (DiagnosticsError, WindowError) as error:
            self.completed.emit(str(error), "failed")
        except (OSError, RuntimeError, ImportError, ValueError, TypeError, AttributeError):
            self.completed.emit("The desktop action is unavailable on this system.", "failed")
        else:
            if not self.isInterruptionRequested():
                self.completed.emit(result, "")
