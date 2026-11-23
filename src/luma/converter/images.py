"""Local-only image conversion with optional decimal-MB size limits.

Originals are never modified; outputs are created exclusively in the selected
directory. Format-specific codecs must be installed locally.
"""

from __future__ import annotations

import math
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

EXTENSIONS = {
    "PNG": ".png",
    "JPEG": ".jpg",
    "WEBP": ".webp",
    "TIFF": ".tiff",
    "BMP": ".bmp",
    "GIF": ".gif",
    "AVIF": ".avif",
}
LOSSY_FORMATS = frozenset({"JPEG", "WEBP", "AVIF"})
MAX_INPUT_BYTES = 250_000_000
MAX_IMAGE_PIXELS = 40_000_000


class ConversionError(ValueError):
    """Unsupported input or failed local conversion."""


class TargetSizeError(ConversionError):
    """An explicitly requested file-size cap could not be satisfied."""


@dataclass(frozen=True, slots=True)
class ConversionResult:
    source: Path
    output: Path
    source_bytes: int
    output_bytes: int
    output_format: str
    width: int
    height: int


def available_output_formats() -> tuple[str, ...]:
    """Expose only formats for which the current Pillow build has encoders."""
    Image.init()
    return tuple(name for name in EXTENSIONS if name in Image.SAVE)


def _encode(frame: Image.Image, path: Path, output_format: str, quality: int | None) -> None:
    prepared = frame
    options: dict[str, int | bool] = {}
    if output_format == "JPEG":
        # JPEG has no alpha: composite with white instead of silently losing data.
        if prepared.mode in {"RGBA", "LA"} or "transparency" in prepared.info:
            rgba = prepared.convert("RGBA")
            white = Image.new("RGB", rgba.size, "white")
            white.paste(rgba, mask=rgba.getchannel("A"))
            prepared = white
        else:
            prepared = prepared.convert("RGB")
    elif output_format == "GIF":
        prepared = prepared.convert("P", palette=Image.Palette.ADAPTIVE)
    elif prepared.mode == "P" and output_format != "PNG":
        prepared = prepared.convert("RGBA")
    if quality is not None:
        options["quality"] = quality
    if output_format == "PNG":
        options["compress_level"] = 6
    prepared.save(path, format=output_format, **options)


def _publish_unique(temp: Path, directory: Path, stem: str, ext: str) -> Path:
    # O_EXCL ('xb') prevents clobbering an original or another conversion.
    for number in range(1, 10_001):
        suffix = "" if number == 1 else f"-{number}"
        output = directory / f"{stem}-converted{suffix}{ext}"
        try:
            with output.open("xb") as destination, temp.open("rb") as source:
                shutil.copyfileobj(source, destination, length=1024 * 1024)
        except FileExistsError:
            continue
        except Exception:
            output.unlink(missing_ok=True)
            raise
        return output
    raise ConversionError("Too many files with the same output name.")


def convert_image(
    source: Path,
    output_directory: Path,
    output_format: str,
    *,
    max_mb: float | None = None,
    allow_resize: bool = False,
    quality: int = 85,
) -> ConversionResult:
    """Convert an image on-device; output is separate from the source.

    A file-size ceiling is enforced in decimal MB only when max_mb is provided.
    Lossy quality is reduced first, then dimensions if allow_resize is True.
    """
    source = Path(source)
    output_directory = Path(output_directory)
    output_format = output_format.upper()
    if output_format not in EXTENSIONS or output_format not in available_output_formats():
        raise ConversionError(f"Encoder unavailable for: {output_format}")
    if not (1 <= quality <= 100):
        raise ValueError("Quality must be between 1 and 100.")
    if max_mb is not None and (not math.isfinite(max_mb) or max_mb <= 0):
        raise ValueError("Target size must be a positive, finite MB value.")
    if source.is_symlink() or not source.is_file():
        raise ConversionError("Select an existing regular image file (not a symbolic link).")
    size = source.stat().st_size
    if size > MAX_INPUT_BYTES:
        raise ConversionError("Input exceeds the 250 MB per-file safety limit.")
    max_bytes = int(max_mb * 1_000_000) if max_mb is not None else None
    if max_bytes is not None and max_bytes < 1:
        raise ValueError("Target size must be at least one byte.")
    output_directory.mkdir(parents=True, exist_ok=True)
    if not output_directory.is_dir():
        raise ConversionError("Output destination is not a directory.")

    try:
        with Image.open(source) as original:
            if original.width * original.height > MAX_IMAGE_PIXELS:
                raise ConversionError("Image exceeds the 40-megapixel processing limit.")
            if getattr(original, "n_frames", 1) > 1:
                raise ConversionError("Animated files need an animation-aware converter.")
            frame = ImageOps.exif_transpose(original)
            frame.load()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as error:
        raise ConversionError(f"Unable to decode input image: {error}") from error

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
            for candidate in candidates:
                try:
                    _encode(
                        resized, temporary, output_format,
                        candidate if output_format in LOSSY_FORMATS else None,
                    )
                except (OSError, ValueError, KeyError) as error:
                    raise ConversionError(f"Encoding failed: {error}") from error
                output_bytes = temporary.stat().st_size
                if max_bytes is None or output_bytes <= max_bytes:
                    published = _publish_unique(
                        temporary, output_directory, source.stem, EXTENSIONS[output_format],
                    )
                    return ConversionResult(
                        source=source,
                        output=published,
                        source_bytes=size,
                        output_bytes=output_bytes,
                        output_format=output_format,
                        width=width,
                        height=height,
                    )
    raise TargetSizeError(
        "Cannot meet the requested MB limit with the selected resizing and quality settings."
    )
