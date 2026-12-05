"""Local-only image conversion with optional decimal-MB size limits.

Originals are never modified; outputs are created exclusively in the selected
directory. Format-specific codecs must be installed locally.
"""

from __future__ import annotations

import math
import tempfile
from collections.abc import Callable
from contextlib import ExitStack, closing, nullcontext
from dataclasses import dataclass, field
from decimal import Decimal
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

from luma.clipboard import MAX_CLIPBOARD_PIXELS, MAX_IMAGE_BYTES

EXTENSIONS = {
    "PNG": ".png",
    "JPEG": ".jpg",
    "WEBP": ".webp",
    "TIFF": ".tiff",
    "BMP": ".bmp",
    "GIF": ".gif",
    "AVIF": ".avif",
    "HEIC": ".heic",
    "HEIF": ".heif",
}
LOSSY_FORMATS = frozenset({"JPEG", "WEBP", "AVIF", "HEIC", "HEIF"})
PROFILE_FORMATS = frozenset({"PNG", "JPEG", "WEBP", "AVIF", "TIFF", "HEIC", "HEIF"})
EXIF_FORMATS = frozenset({"PNG", "JPEG", "WEBP", "AVIF"})
ALPHA_FORMATS = frozenset({"PNG", "WEBP", "AVIF", "TIFF"})
MAX_INPUT_BYTES = 250_000_000
MAX_IMAGE_PIXELS = 40_000_000


class ConversionError(ValueError):
    """Unsupported input or failed local conversion."""


class TargetSizeError(ConversionError):
    """An explicitly requested file-size cap could not be satisfied."""


@dataclass(frozen=True, slots=True)
class ClipboardImage:
    data: bytes = field(repr=False)

    @property
    def name(self) -> str:
        return "Clipboard image"

    @property
    def stem(self) -> str:
        return "clipboard-image"


@dataclass(frozen=True, slots=True)
class ConversionResult:
    source: Path | ClipboardImage
    output: Path
    source_bytes: int
    output_bytes: int
    output_format: str
    width: int
    height: int
    notices: tuple[str, ...] = ()


def available_output_formats() -> tuple[str, ...]:
    """Expose only formats that the installed codecs can write."""
    from luma.converter.heif import HEIF_FORMATS, heif_encoder

    Image.init()
    raster = tuple(name for name in EXTENSIONS if name not in HEIF_FORMATS and name in Image.SAVE)
    return raster + tuple(name for name in HEIF_FORMATS if heif_encoder(name) is not None)


def _prepare(frame: Image.Image, output_format: str) -> tuple[Image.Image, list[str]]:
    prepared = frame
    notices = []
    transparency = "A" in frame.getbands() or "transparency" in frame.info
    if transparency and output_format in {"JPEG", "BMP", "GIF"}:
        with closing(frame.convert("RGBA")) if frame.mode != "RGBA" else nullcontext(frame) as rgba:
            prepared = Image.new("RGB", rgba.size, "white")
            prepared.paste(rgba, mask=rgba)
        notices.append("Transparent areas were composited on white.")
    elif output_format in LOSSY_FORMATS:
        mode = "RGBA" if transparency else "RGB"
        if frame.mode != mode:
            prepared = frame.convert(mode)
    elif prepared.mode == "P" and output_format != "PNG":
        prepared = prepared.convert("RGBA")
    if output_format == "GIF":
        with closing(prepared) if prepared is not frame else nullcontext(prepared):
            prepared = prepared.convert("P", palette=Image.Palette.ADAPTIVE)
    if transparency and output_format in ALPHA_FORMATS and "A" not in prepared.getbands():
        prepared = prepared.convert("RGBA")
    return prepared, notices


def _encode(
    frame: Image.Image, path: Path, output_format: str, quality: int | None, metadata: dict[str, bytes],
) -> None:
    if output_format in ("HEIC", "HEIF"):
        from luma.converter.heif import export_heif

        export_heif(frame, path, output_format, quality if quality is not None else 85, metadata)
        return
    options: dict[str, int | bytes] = dict(metadata)
    if quality is not None:
        options["quality"] = quality
    if output_format == "PNG":
        options["compress_level"] = 6
    frame.save(path, format=output_format, **options)


def _check_cancel(stop_requested: Callable[[], bool] | None) -> None:
    if stop_requested is not None and stop_requested():
        raise InterruptedError("Image conversion cancelled.")


def publish_unique(
    temp: Path, directory: Path, stem: str, ext: str, stop_requested: Callable[[], bool] | None,
) -> Path:
    # O_EXCL ('xb') prevents clobbering an original or another conversion.
    for number in range(1, 10_001):
        suffix = "" if number == 1 else f"-{number}"
        output = directory / f"{stem}-converted{suffix}{ext}"
        try:
            destination = output.open("xb")
        except FileExistsError:
            continue
        try:
            with destination, temp.open("rb") as source:
                while chunk := source.read(1024 * 1024):
                    _check_cancel(stop_requested)
                    destination.write(chunk)
                if destination.tell() != temp.stat().st_size:
                    raise OSError("Could not write the complete converted image.")
        except BaseException:
            output.unlink(missing_ok=True)
            raise
        return output
    raise ConversionError("Too many files with the same output name.")


def load_static_image(source: Path) -> tuple[Image.Image, int]:
    if source.is_symlink() or not source.is_file():
        raise ConversionError("Select an existing regular image file (not a symbolic link).")
    size = source.stat().st_size
    if size > MAX_INPUT_BYTES:
        raise ConversionError("Input exceeds the 250 MB per-file safety limit.")
    from luma.converter.detect import detect

    # Content decides the decoder, so a HEIC saved as .jpg still converts.
    kind = detect(source)
    if kind.category != "image":
        raise ConversionError(f"{source.name} is a {kind.name}, not an image. Use the matching Converter category.")
    if kind.svg:
        from luma.converter.qt_images import load_svg

        return load_svg(source), size
    if kind.heif:
        from luma.converter.heif import read_heif

        return read_heif(source), size
    try:
        with Image.open(source) as original:
            if original.width * original.height > MAX_IMAGE_PIXELS:
                raise ConversionError("Image exceeds the 40-megapixel processing limit.")
            if getattr(original, "n_frames", 1) > 1:
                raise ConversionError("Animated files need an animation-aware converter.")
            ImageOps.exif_transpose(original, in_place=True)
            frame = original
    except ConversionError:
        raise
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError, Image.DecompressionBombError) as error:
        raise ConversionError("This image could not be decoded. Check that the file is intact.") from error
    return frame, size


def load_clipboard_image(source: ClipboardImage) -> Image.Image:
    if not 0 < len(source.data) <= MAX_IMAGE_BYTES:
        raise ConversionError("Copy an image of at most 8 MiB.")
    try:
        with Image.open(BytesIO(source.data), formats=("PNG", "JPEG", "TIFF", "DIB", "BMP")) as original:
            if not 0 < original.width * original.height <= MAX_CLIPBOARD_PIXELS:
                raise ConversionError("Clipboard images must be at most 12 megapixels.")
            if getattr(original, "n_frames", 1) != 1:
                raise ConversionError("Copy a single static image.")
            ImageOps.exif_transpose(original, in_place=True)
            frame = original
            return frame
    except ConversionError:
        raise
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as error:
        raise ConversionError("The clipboard image is corrupt or uses an unsupported format.") from error


def load_image_source(source: Path | ClipboardImage) -> tuple[Image.Image, int]:
    if isinstance(source, ClipboardImage):
        return load_clipboard_image(source), len(source.data)
    return load_static_image(source)


def convert_image(
    source: Path | ClipboardImage,
    output_directory: Path,
    output_format: str,
    *,
    max_mb: float | None = None,
    allow_resize: bool = False,
    quality: int = 85,
    max_edge: int | None = None,
    preserve_exif: bool = False,
    stop_requested: Callable[[], bool] | None = None,
) -> ConversionResult:
    """Convert an image on-device; output is separate from the source.

    A file-size ceiling is enforced in decimal MB only when max_mb is provided.
    Lossy quality is reduced first, then dimensions if allow_resize is True.
    """
    if not isinstance(source, ClipboardImage):
        source = Path(source)
    else:
        preserve_exif = False
    output_directory = Path(output_directory)
    output_format = output_format.upper()
    _check_cancel(stop_requested)
    if output_format not in EXTENSIONS or output_format not in available_output_formats():
        raise ConversionError(f"Encoder unavailable for: {output_format}")
    if not (1 <= quality <= 100):
        raise ValueError("Quality must be between 1 and 100.")
    if max_edge is not None and max_edge < 1:
        raise ValueError("The longest edge must be at least one pixel.")
    if max_mb is not None and (not math.isfinite(max_mb) or max_mb <= 0):
        raise ValueError("Target size must be a positive, finite MB value.")
    max_bytes = int(Decimal(str(max_mb)) * 1_000_000) if max_mb is not None else None
    if max_bytes is not None and max_bytes < 1:
        raise ValueError("Target size must be at least one byte.")
    with ExitStack() as images:
        frame, size = load_image_source(source)
        images.callback(frame.close)
        icc = frame.info.get("icc_profile")
        exif = frame.getexif() if preserve_exif else None
        output_directory.mkdir(parents=True, exist_ok=True)
        if not output_directory.is_dir():
            raise ConversionError("Output destination is not a directory.")

        _check_cancel(stop_requested)
        input_mode = frame.mode
        prepared, notices = _prepare(frame, output_format)
        if prepared is not frame:
            images.callback(prepared.close)
            frame.close()
            frame = prepared
        metadata = {}
        if preserve_exif and not exif and isinstance(source, Path) and source.suffix.casefold() in (".heic", ".heif"):
            notices.append("The codec supplied no EXIF metadata from this HEIC/HEIF input.")
        if isinstance(icc, bytes) and icc:
            same_color_space = frame.mode == input_mode or {frame.mode, input_mode} <= {"P", "RGB", "RGBA"}
            if output_format in PROFILE_FORMATS and same_color_space:
                metadata["icc_profile"] = icc
            else:
                notices.append("The source color profile could not be carried over to this output.")
        if preserve_exif and exif:
            from luma.converter.heif import HEIF_FORMATS, heif_encoder

            if output_format in EXIF_FORMATS or (output_format in HEIF_FORMATS and heif_encoder(output_format) == "pillow"):
                metadata["exif"] = exif.tobytes()
            else:
                notices.append("EXIF metadata could not be carried over to this output.")
        frame.info.clear()
        if max_edge is not None and max(frame.size) > max_edge:
            frame.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)

        attempts = (1.0,) if not allow_resize else tuple(0.85 ** index for index in range(12))
        candidates = (
            [quality] if max_bytes is None or output_format not in LOSSY_FORMATS
            else sorted({quality, *(value for value in (75, 60, 45, 30, 18) if value <= quality)}, reverse=True)
        )
        # Keep temporary bytes out of the working folder and never overwrite source.
        with tempfile.TemporaryDirectory(prefix=".luma-convert-", dir=output_directory) as temp_dir:
            temporary = Path(temp_dir) / "candidate"
            for scale in attempts:
                width = max(1, round(frame.width * scale))
                height = max(1, round(frame.height * scale))
                resized = (
                    frame if (width, height) == frame.size
                    else frame.resize((width, height), Image.Resampling.LANCZOS)
                )
                with closing(resized) if resized is not frame else nullcontext(resized):
                    for candidate in candidates:
                        _check_cancel(stop_requested)
                        try:
                            _encode(
                                resized, temporary, output_format,
                                candidate if output_format in LOSSY_FORMATS else None,
                                metadata,
                            )
                        except ConversionError:
                            raise
                        except (OSError, ValueError, KeyError, RuntimeError) as error:
                            raise ConversionError("The selected format could not encode this image.") from error
                        _check_cancel(stop_requested)
                        output_bytes = temporary.stat().st_size
                        if max_bytes is None or output_bytes <= max_bytes:
                            published = publish_unique(
                                temporary, output_directory, source.stem, EXTENSIONS[output_format], stop_requested,
                            )
                            return ConversionResult(
                                source=source,
                                output=published,
                                source_bytes=size,
                                output_bytes=output_bytes,
                                output_format=output_format,
                                width=width,
                                height=height,
                                notices=tuple(notices),
                            )
        raise TargetSizeError(
            "Cannot meet the requested MB limit with the selected resizing and quality settings."
        )
