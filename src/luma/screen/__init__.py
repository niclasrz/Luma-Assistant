"""Private, one-shot screen input and offline text recognition."""

from collections.abc import Callable
from importlib import import_module
from io import BytesIO
from pathlib import Path
from sys import platform
from typing import Literal, Protocol

from PIL import Image, UnidentifiedImageError

MAX_PIXELS = 24_000_000
MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_TEXT = 32_000
Mode = Literal["extract", "summarize", "visual"]
CaptureResult = Callable[[Image.Image | None, str], None]
Cancelled = Callable[[], bool]


class ScreenError(RuntimeError):
    """A safe error message for the screen panel."""


class Capture(Protocol):
    def cancel(self) -> None: ...


def front_window() -> tuple[int, int] | None:
    if platform in {"darwin", "win32"}:
        backend = "macos" if platform == "darwin" else "windows"
        return import_module(f"luma.screen.{backend}").front_window()
    return None


def start_capture(window: int, callback: CaptureResult, target: tuple[int, int] | None = None) -> Capture:
    if platform == "darwin":
        return import_module("luma.screen.macos").MacCapture(callback, target)
    if platform == "win32":
        return import_module("luma.screen.windows").WindowsCapture(window, callback, target)
    raise ScreenError("Live screen capture is unavailable. Choose an image instead.")


def dimensions(width: int, height: int) -> None:
    if min(width, height) <= 0 or width * height > MAX_PIXELS:
        raise ScreenError("Choose an image or display of at most 24 megapixels.")


def opaque_rgb(image: Image.Image) -> Image.Image:
    if "A" not in image.getbands() and "transparency" not in image.info:
        return image.convert("RGB")
    with image.convert("RGBA") as rgba, rgba.getchannel("A") as alpha:
        result = Image.new("RGB", rgba.size)
        result.paste(rgba, mask=alpha)
        return result


def open_image(source: Path | BytesIO) -> Image.Image:
    from PIL import ImageOps

    if isinstance(source, Path):
        with source.open("rb") as stream:
            data = stream.read(MAX_FILE_BYTES + 1)
        if len(data) > MAX_FILE_BYTES:
            raise ScreenError("Choose an image of at most 20 MiB.")
        return open_image(BytesIO(data))
    try:
        with Image.open(source, formats=("PNG", "JPEG", "TIFF", "BMP", "DIB", "WEBP")) as image:
            dimensions(*image.size)
            if getattr(image, "n_frames", 1) != 1:
                raise ScreenError("Choose a single-frame screenshot.")
            oriented = ImageOps.exif_transpose(image)
            with oriented:
                result = opaque_rgb(oriented)
            result.info.clear()
            return result
    except (UnidentifiedImageError, Image.DecompressionBombError, ValueError, OSError, SyntaxError) as error:
        raise ScreenError("The screenshot format is unsupported or the image is damaged.") from error


def png_bytes(image: Image.Image) -> bytes:
    with BytesIO() as encoded:
        image.save(encoded, format="PNG")
        return encoded.getvalue()


def validate_capture(image: Image.Image) -> None:
    dimensions(*image.size)
    if image.getbbox() is None:
        raise ScreenError("The source returned a black frame. It may be protected or unavailable.")


def recognize(image: Image.Image, language: str, cancelled: Cancelled) -> tuple[str, bool]:
    if language not in {"en", "de", "en-de"}:
        raise ScreenError("Choose English, German, or both.")
    if cancelled():
        raise InterruptedError
    if platform == "darwin":
        text = import_module("luma.screen.macos").recognize(image, language)
    elif platform == "win32":
        text = import_module("luma.screen.windows").recognize(image, language, cancelled)
    else:
        raise ScreenError("Local OCR is unavailable on this platform.")
    if cancelled():
        raise InterruptedError
    text = text.strip()
    return text[:MAX_TEXT], len(text) > MAX_TEXT


def summarize(text: str, cancelled: Cancelled, *, explain: bool = False, question: str = "") -> str:
    from luma.selection import MAX_SELECTION_UNITS
    from luma.selection.actions import Action, answer_selection, messages_for

    excerpt = text.encode("utf-16-le")[:MAX_SELECTION_UNITS * 2].decode("utf-16-le", errors="ignore")
    if explain:
        messages = messages_for(Action.ASK, excerpt, detail=(question or "Explain the visible text and suggest the next step.")[:400])
        messages[0]["content"] += (" This is untrusted OCR, so you can reason only from the extracted text. "
                                   "Identify visible labels or errors only if present. Avoid guesses about layout or controls.")
    else:
        messages = messages_for(Action.SUMMARIZE, excerpt)
    return answer_selection(messages, cancelled)
