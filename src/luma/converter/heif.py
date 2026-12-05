"""Select HEIF codecs that can encode and decode a real test image."""

import re
from functools import cache
from importlib import import_module
from io import BytesIO
from pathlib import Path
from types import ModuleType

from PIL import Image, ImageOps
from PySide6.QtCore import QBuffer, QByteArray, QIODevice
from PySide6.QtGui import QColor, QColorSpace, QImage, QImageReader, QImageWriter

from luma.converter.images import MAX_IMAGE_PIXELS, ConversionError
from luma.converter.qt_images import load_heif as read_qt_heif

HEIF_FORMATS = ("HEIC", "HEIF")
_SUPPORTED_LIBHEIF = (1, 23, 7)


@cache
def _pillow_heif() -> ModuleType | None:
    try:
        module = import_module("pillow_heif")
        version = str(module.libheif_info()["libheif"])
        match = re.match(r"^(\d+)\.(\d+)\.(\d+)(?:$|[-+])", version)
        if match is not None and tuple(map(int, match.groups())) >= _SUPPORTED_LIBHEIF:
            return module
    except (ImportError, OSError, AttributeError, RuntimeError, KeyError):
        pass
    return None


def _write_qt_image(writer: QImageWriter, frame: Image.Image, profile: bytes | None) -> bool:
    alpha = "A" in frame.getbands()
    mode = "RGBA" if alpha else "RGB"
    pixel_format = QImage.Format.Format_RGBA8888 if alpha else QImage.Format.Format_RGB888
    if frame.mode == mode:
        data = frame.tobytes()
    else:
        with frame.convert(mode) as converted:
            data = converted.tobytes()
    # The writer is synchronous. Keep the immutable pixel buffer alive until
    # it returns so Qt can read it without making a second full-size copy.
    image = QImage(data, frame.width, frame.height, frame.width * len(mode), pixel_format)
    if image.isNull():
        raise ConversionError("Could not allocate an image for HEIC/HEIF encoding.")
    if profile:
        color = QColorSpace.fromIccProfile(QByteArray(profile))
        if not color.isValid():
            raise ConversionError("The image contains an invalid color profile.")
        image.setColorSpace(color)
    return writer.write(image)


@cache
def _qt_encoder(format_name: str) -> bool:
    codec = format_name.lower().encode("ascii")
    if codec not in {bytes(item.data()).lower() for item in QImageWriter.supportedImageFormats()}:
        return False
    stream = QBuffer()
    if not stream.open(QIODevice.OpenModeFlag.ReadWrite):
        return False
    image = QImage(32, 32, QImage.Format.Format_RGBA8888)
    image.fill(QColor(36, 72, 104, 128))
    writer = QImageWriter(stream, QByteArray(codec))
    writer.setQuality(75)
    if not writer.write(image) or not stream.seek(0):
        return False
    reader = QImageReader(stream, QByteArray(codec))
    decoded = reader.read()
    return (
        bytes(stream.data().data())[4:8] == b"ftyp" and decoded.size() == image.size()
        and decoded.pixelColor(15, 15).alpha() in range(120, 137)
    )


@cache
def _pillow_encoder() -> bool:
    codec = _pillow_heif()
    if codec is None:
        return False
    try:
        with BytesIO() as data:
            codec.from_pillow(Image.new("RGBA", (32, 32), (36, 72, 104, 127))).save(data, quality=75)
            content = data.getvalue()
        image = codec.open_heif(content)
        return content[4:8] == b"ftyp" and image.size == (32, 32) and image.to_pillow().getpixel((15, 15))[3] == 127
    except (OSError, ValueError, RuntimeError, EOFError):
        return False


def heif_encoder(format_name: str) -> str | None:
    if _qt_encoder(format_name):
        return "qt"
    return "pillow" if _pillow_encoder() else None


def read_heif(source: Path) -> Image.Image:
    if (codec := _pillow_heif()) is None:
        return read_qt_heif(source)
    try:
        image = codec.open_heif(str(source), convert_hdr_to_8bit=True)
        if len(image) != 1:
            raise ConversionError("Only single-image HEIC/HEIF files are supported.")
        width, height = image.size
        if width < 1 or height < 1 or width * height > MAX_IMAGE_PIXELS:
            raise ConversionError("The image has invalid dimensions or exceeds the 40-megapixel processing limit.")
        frame = image.to_pillow()
        ImageOps.exif_transpose(frame, in_place=True)
        return frame
    except ConversionError:
        raise
    except (OSError, ValueError, RuntimeError, EOFError) as error:
        raise ConversionError("The local HEIC/HEIF decoder could not read this image.") from error


def export_heif(
    frame: Image.Image, path: Path, format_name: str, quality: int, metadata: dict[str, bytes],
) -> None:
    backend = heif_encoder(format_name)
    if backend == "qt":
        writer = QImageWriter(str(path), QByteArray(format_name.lower().encode("ascii")))
        writer.setQuality(quality)
        if not _write_qt_image(writer, frame, metadata.get("icc_profile")):
            raise ConversionError("The system codec could not encode this HEIC/HEIF image.")
    elif backend == "pillow" and (codec := _pillow_heif()) is not None:
        codec.from_pillow(frame).save(
            path, quality=quality, exif=metadata.get("exif"), icc_profile=metadata.get("icc_profile"), xmp=None,
        )
    else:
        raise ConversionError("A working HEIC/HEIF encoder is unavailable.")
