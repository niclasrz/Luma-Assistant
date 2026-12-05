"""Read static HEIF and bounded, self-contained SVG through the Qt codecs."""

import re
import sys
from importlib import import_module
from pathlib import Path
from xml.etree import ElementTree

from PIL import Image
from PySide6.QtCore import QByteArray, QSize, Qt
from PySide6.QtGui import QImage, QImageReader, QPainter

from luma.converter.images import MAX_IMAGE_PIXELS, ConversionError

_SVG = "{http://www.w3.org/2000/svg}"
_ELEMENTS = frozenset({
    "svg", "g", "title", "desc", "path", "rect", "circle", "ellipse", "line", "polyline", "polygon",
    "defs", "linearGradient", "radialGradient", "stop", "clipPath",
})
_ATTRIBUTES = frozenset({
    "id", "version", "viewBox", "preserveAspectRatio", "width", "height", "x", "y", "x1", "x2", "y1", "y2",
    "cx", "cy", "r", "rx", "ry", "fx", "fy", "d", "points", "transform", "display", "visibility",
    "fill", "stroke", "fill-rule", "fill-opacity", "stroke-width", "stroke-opacity",
    "stroke-linecap", "stroke-linejoin", "stroke-miterlimit", "stroke-dasharray", "stroke-dashoffset",
    "opacity", "offset", "stop-color", "stop-opacity", "gradientUnits", "gradientTransform", "spreadMethod",
    "clip-path", "clipPathUnits", "clip-rule", "color",
})


def _check_size(size: QSize) -> None:
    if size.isEmpty() or size.width() * size.height() > MAX_IMAGE_PIXELS:
        raise ConversionError("The image has invalid dimensions or exceeds the 40-megapixel processing limit.")


def _to_pillow(image: QImage) -> Image.Image:
    if image.isNull():
        raise ConversionError("The local image codec could not decode this file.")
    _check_size(image.size())
    rgba = image.convertToFormat(QImage.Format.Format_RGBA8888)
    pixels = rgba.constBits()
    if pixels is None:
        raise ConversionError("Could not allocate memory for the decoded image.")
    frame = Image.frombytes("RGBA", (rgba.width(), rgba.height()), pixels, "raw", "RGBA", rgba.bytesPerLine())
    profile = rgba.colorSpace().iccProfile().data()
    if profile:
        frame.info["icc_profile"] = bytes(profile)
    return frame


def load_heif(source: Path) -> Image.Image:
    supported = {bytes(fmt.data()).lower() for fmt in QImageReader.supportedImageFormats()}
    # Content detection already identified HEIF, so a misleading extension must not pick the plugin.
    named = source.suffix.removeprefix(".").lower().encode("ascii", "ignore")
    codec = next((name for name in (named, b"heic", b"heif") if name in (b"heic", b"heif") and name in supported), None)
    if codec is None:
        raise ConversionError("A local HEIC/HEIF decoder is unavailable.")
    reader = QImageReader(str(source), QByteArray(codec))
    reader.setAutoTransform(True)
    _check_size(reader.size())
    count = reader.imageCount()
    if count <= 0 and sys.platform == "darwin":
        # Some Qt HEIF builds do not report the item count.
        foundation = import_module("Foundation")
        quartz = import_module("Quartz")
        url = foundation.NSURL.fileURLWithPath_(str(source.absolute()))
        container = quartz.CGImageSourceCreateWithURL(url, None)
        count = int(quartz.CGImageSourceGetCount(container)) if container is not None else 0
    if count != 1:
        raise ConversionError("Only single-image HEIC/HEIF files are supported.")
    return _to_pillow(reader.read())


def load_svg(source: Path) -> Image.Image:
    from PySide6.QtSvg import QSvgRenderer

    try:
        with source.open("rb") as stream:
            data = stream.read(500_001)
        if len(data) > 500_000:
            raise ConversionError("SVG imports are limited to 500 KB.")
        xml = data.decode("utf-8-sig")
        if "<!DOCTYPE" in xml or "<!ENTITY" in xml:
            raise ConversionError("SVG document type declarations are unsupported.")
        root = ElementTree.fromstring(xml)
    except (UnicodeError, ElementTree.ParseError) as error:
        raise ConversionError("Choose a valid UTF-8 SVG.") from error
    if root.tag != _SVG + "svg":
        raise ConversionError("Choose an SVG with the standard SVG namespace.")
    for count, element in enumerate(root.iter(), 1):
        if count > 10_000 or not element.tag.startswith(_SVG) or element.tag.removeprefix(_SVG) not in _ELEMENTS:
            raise ConversionError("This SVG contains unsupported or complex elements.")
        for attr, value in element.attrib.items():
            if attr not in _ATTRIBUTES or (
                "url" in value.casefold() and not re.fullmatch(r"url\(#[a-zA-Z0-9_.-]+\)", value)
            ):
                raise ConversionError("Use a self-contained SVG with supported vector styling.")
        element.tag = element.tag.removeprefix(_SVG)
    # Serialize the validated tree, which omits processing instructions and comments.
    root.set("xmlns", _SVG[1:-1])
    renderer = QSvgRenderer(QByteArray(ElementTree.tostring(root, encoding="utf-8")))
    if not renderer.isValid() or renderer.animated():
        raise ConversionError("Choose a valid static SVG.")
    size = renderer.defaultSize()
    _check_size(size)
    image = QImage(size, QImage.Format.Format_RGBA8888)
    if image.isNull():
        raise ConversionError("Could not allocate memory for the SVG image.")
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    try:
        renderer.render(painter)
    finally:
        painter.end()
    return _to_pillow(image)
