"""WinRT picker bridge and optional Tesseract executable for Windows."""

import ctypes
import os
import subprocess
import sys
import time
from ctypes import wintypes
from functools import cache
from pathlib import Path
from typing import ClassVar

from PIL import Image

from luma.screen import (
    Cancelled,
    CaptureResult,
    ScreenError,
    dimensions,
    opaque_rgb,
    png_bytes,
)


def front_window() -> tuple[int, int] | None:
    loader = getattr(ctypes, "WinDLL", None)
    if loader is None:
        return None
    user = loader("user32", use_last_error=True)
    focused = user.GetForegroundWindow
    focused.argtypes, focused.restype = (), wintypes.HWND
    window_pid = user.GetWindowThreadProcessId
    window_pid.argtypes, window_pid.restype = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD)), wintypes.DWORD
    handle, pid = focused(), wintypes.DWORD()
    if handle and window_pid(handle, ctypes.byref(pid)) and pid.value != os.getpid():
        return pid.value, int(handle)
    return None


@cache
def capture_library():
    root = getattr(sys, "_MEIPASS", None)
    if root is None:
        path = Path(__file__).resolve().parents[3] / "build/native/Release/luma_capture.dll"
    else:
        path = Path(root) / "luma/screen/luma_capture.dll"
    try:
        dll = ctypes.CDLL(str(path))
        callback_type = ctypes.CFUNCTYPE(None, ctypes.c_int, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p)
        dll.luma_capture_start.argtypes = (ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, callback_type)
        dll.luma_capture_start.restype = ctypes.c_void_p
        dll.luma_capture_close.argtypes = (ctypes.c_void_p, ctypes.c_bool)
        dll.luma_capture_close.restype = None
        return dll, callback_type
    except (OSError, AttributeError) as error:
        raise ScreenError("Windows screen capture is unavailable. Choose an image instead.") from error


class WindowsCapture:
    # Keep the trampoline alive until native code delivers its one callback.
    active: ClassVar[set["WindowsCapture"]] = set()

    def __init__(self, window: int, callback: CaptureResult, target: tuple[int, int] | None = None) -> None:
        self.callback: CaptureResult | None = callback
        self.dll, callback_type = capture_library()
        self._native_callback = callback_type(self._complete)
        self.active.add(self)
        pid, selected = target or (0, 0)
        self.handle = self.dll.luma_capture_start(window, selected, pid, self._native_callback)

    def cancel(self) -> None:
        self.callback = None
        self._close(True)

    def _close(self, cancel: bool) -> None:
        if self.handle:
            self.dll.luma_capture_close(self.handle, cancel)
            self.handle = None

    def _complete(self, status: int, width: int, height: int, data: int) -> None:
        try:
            self._read_result(status, width, height, data)
        finally:
            self.active.discard(self)

    def _read_result(self, status: int, width: int, height: int, data: int) -> None:
        if status == 0:
            try:
                dimensions(width, height)
                raw = ctypes.string_at(data, width * height * 4)
                with Image.frombytes("RGBA", (width, height), raw, "raw", "BGRA") as frame:
                    image = opaque_rgb(frame)
            except (ScreenError, ValueError, MemoryError):
                self._deliver(None, "The captured Windows frame could not be read.")
            else:
                self._deliver(image, "")
            return
        self._deliver(None, {
            1: "Screen selection cancelled.", 2: "Windows denied screen access. Choose an image instead.",
            3: "Windows screen capture is unavailable. Choose an image instead.",
            4: "Choose a smaller screen source.", 5: "The screen did not deliver a frame. Try another source.",
        }.get(status, "Screen capture failed."))

    def _deliver(self, image: Image.Image | None, error: str) -> None:
        receiver = self.callback
        if receiver is not None:
            receiver(image, error)
        elif image is not None:
            image.close()


def _tesseract() -> tuple[Path, Path]:
    # Search application-owned or standard install directories only.
    bundle = Path(getattr(sys, "_MEIPASS", Path(__file__).parent))
    roots = [bundle / "luma/screen/tesseract"]
    for key in ("ProgramW6432", "ProgramFiles"):
        if directory := os.environ.get(key):
            roots.append(Path(directory) / "Tesseract-OCR")
    for root in roots:
        executable, data = root / "tesseract.exe", root / "tessdata"
        if executable.is_file() and data.is_dir():
            return executable, data
    raise ScreenError("Install Tesseract OCR with English and German language data to use Windows OCR.")


def recognize(image: Image.Image, language: str, cancelled: Cancelled) -> str:
    return run_tesseract(*_tesseract(), image, language, cancelled)


def run_tesseract(
    executable: Path, data: Path, image: Image.Image, language: str, cancelled: Cancelled,
) -> str:
    languages = {"en": "eng", "de": "deu", "en-de": "eng+deu"}
    selection = languages[language]
    if any(not (data / f"{name}.traineddata").is_file() for name in selection.split("+")):
        raise ScreenError("The selected Tesseract language data is missing.")
    if cancelled():
        raise InterruptedError
    command = [str(executable), "stdin", "stdout", "--tessdata-dir", str(data), "-l", selection, "--psm", "3"]
    encoded = png_bytes(image)
    with subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ) as process:
        deadline = time.monotonic() + 20
        try:
            while True:
                if cancelled():
                    raise InterruptedError
                if time.monotonic() >= deadline:
                    raise ScreenError("OCR timed out. Try selecting a smaller area.")
                try:
                    result, _ = process.communicate(encoded, timeout=0.15)
                    break
                except subprocess.TimeoutExpired:
                    encoded = None
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()
        if process.returncode != 0:
            raise ScreenError("Tesseract could not read this image. Check its language data.")
    return result.decode("utf-8", errors="replace")
