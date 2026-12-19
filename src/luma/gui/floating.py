"""Apply the normal or floating window level without activating the panel."""

import ctypes
import logging
from ctypes import wintypes
from importlib import import_module

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QWidget


class FloatingPanel(QObject):
    outside = Signal()

    def __init__(self, panel: QWidget):
        super().__init__(panel)
        self.panel = panel
        self.monitor = None
        self.mouse = QTimer(self, interval=50)
        self.mouse.timeout.connect(self._poll_buttons)
        self.pressed = True
        self.listening = False
        self.outside.connect(self._dismiss, Qt.ConnectionType.QueuedConnection)

    def apply(self, pinned: bool, dismiss: bool) -> None:
        if not self.panel.isVisible():
            return
        platform = QGuiApplication.platformName()
        try:
            if platform == "cocoa":
                kit = import_module("AppKit")
                view = import_module("objc").objc_object(c_void_p=int(self.panel.winId()))
                window = view.window()
                window.setHidesOnDeactivate_(False)
                window.setLevel_(kit.NSFloatingWindowLevel if pinned else kit.NSNormalWindowLevel)
            elif platform == "windows":
                user = import_module("ctypes").windll.user32
                position = user.SetWindowPos
                position.argtypes = (wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                     ctypes.c_int, ctypes.c_int, wintypes.UINT)
                # SWP_NOMOVE | NOSIZE | NOACTIVATE | NOOWNERZORDER.
                if not position(int(self.panel.winId()), -1 if pinned else -2, 0, 0, 0, 0, 0x213):
                    raise OSError("SetWindowPos failed")
            if dismiss and not self.listening:
                self.listening = True
                app = QApplication.instance()
                if app:
                    app.installEventFilter(self)
                if platform == "cocoa":
                    kit = import_module("AppKit")
                    mask = kit.NSEventMaskLeftMouseDown | kit.NSEventMaskRightMouseDown | kit.NSEventMaskOtherMouseDown
                    self.monitor = kit.NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(
                        mask, lambda _: self.outside.emit())
                elif platform == "windows":
                    self.mouse.start()
            elif not dismiss:
                self.stop()
        except (AttributeError, ImportError, OSError, RuntimeError):
            logging.getLogger(__name__).warning("Could not apply native panel preference", exc_info=True)

    def _poll_buttons(self) -> None:
        user = import_module("ctypes").windll.user32
        pressed = any(user.GetAsyncKeyState(key) & 0x8000 for key in (1, 2, 4))
        if pressed and not self.pressed and QApplication.applicationState() != Qt.ApplicationState.ApplicationActive:
            self.outside.emit()
        self.pressed = pressed

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (event.type() == QEvent.Type.MouseButtonPress and isinstance(watched, QWidget)
                and watched.window() is not self.panel and not self.panel.isAncestorOf(watched)):
            self._dismiss()
        return False

    def _dismiss(self) -> None:
        if (self.listening and self.panel.isVisible() and QApplication.activeModalWidget() is None
                and QApplication.activePopupWidget() is None):
            self.panel.close()

    def stop(self) -> None:
        self.mouse.stop()
        if self.monitor is not None:
            import_module("AppKit").NSEvent.removeMonitor_(self.monitor)
            self.monitor = None
        if self.listening and (app := QApplication.instance()):
            app.removeEventFilter(self)
        self.listening = False
