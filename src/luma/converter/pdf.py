"""Convert between image files and PDF pages with local Qt codecs."""

import math
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, suppress
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from PIL import Image
from PySide6.QtCore import QRectF, QSize
from PySide6.QtGui import QImage, QPageSize, QPainter, QPdfWriter

from luma.converter.images import ConversionError, load_static_image, publish_unique

if TYPE_CHECKING:
    from PySide6.QtPdf import QPdfDocument

MAX_PDF_BYTES = 100_000_000
MAX_PDF_PAGES = 100
MAX_PAGE_PIXELS = 20_000_000
MAX_TOTAL_PIXELS = 200_000_000


def _check_cancel(stop_requested: Callable[[], bool] | None) -> None:
    if stop_requested is not None and stop_requested():
        raise InterruptedError("PDF export cancelled.")


def validate_source(source: Path) -> int:
    if source.is_symlink() or not source.is_file() or source.suffix.lower() != ".pdf":
        raise ConversionError("Choose an existing PDF file.")
    size = source.stat().st_size
    if not 0 < size <= MAX_PDF_BYTES:
        raise ConversionError("Choose a non-empty PDF up to 100 MB.")
    return size


@contextmanager
def open_pdf(source: Path) -> Iterator["QPdfDocument"]:
    try:
        from PySide6.QtPdf import QPdfDocument
    except ImportError as error:
        raise ConversionError("The PDF renderer is unavailable in this build.") from error
    document = QPdfDocument()
    try:
        status = document.load(str(source))
        if status in {QPdfDocument.Error.IncorrectPassword, QPdfDocument.Error.UnsupportedSecurityScheme}:
            raise ConversionError("Use an unlocked copy of this PDF.")
        if status != QPdfDocument.Error.None_:
            raise ConversionError("Luma could not read this PDF.")
        if not 1 <= document.pageCount() <= MAX_PDF_PAGES:
            raise ConversionError("Choose a PDF containing 1 to 100 pages.")
        yield document
    finally:
        document.close()


def images_to_pdf(
    sources: Sequence[Path],
    output_directory: Path,
    *,
    max_edge: int | None = None,
    on_page: Callable[[int, int], None] | None = None,
    stop_requested: Callable[[], bool] | None = None,
) -> Path:
    """Export the selected static images to an A4 PDF in their original order."""
    if not 1 <= len(sources) <= MAX_PDF_PAGES:
        raise ConversionError("Choose 1 to 100 images for a PDF.")
    if max_edge is not None and max_edge < 1:
        raise ValueError("The longest edge must be at least one pixel.")
    _check_cancel(stop_requested)
    output_directory.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".luma-images-pdf-", dir=output_directory) as temporary:
        staged = Path(temporary) / "images.pdf"
        writer = QPdfWriter(str(staged))
        writer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
        writer.setResolution(144)
        writer.setCreator("Luma Assistant")
        painter = QPainter(writer)
        if not painter.isActive():
            raise ConversionError("Could not start writing the PDF.")
        try:
            width, height = writer.width(), writer.height()
            limit = (width, height) if max_edge is None else (min(width, max_edge), min(height, max_edge))
            for index, source in enumerate(sources):
                _check_cancel(stop_requested)
                try:
                    frame, _size = load_static_image(source)
                except ConversionError as error:
                    raise ConversionError(f"{source.name}: {error}") from error
                if index and not writer.newPage():
                    raise ConversionError("Could not start a new PDF page.")
                frame = frame.convert("RGBA")
                frame.thumbnail(limit, Image.Resampling.LANCZOS)
                flattened = Image.new("RGB", frame.size, "white")
                flattened.paste(frame, mask=frame.getchannel("A"))
                data = flattened.tobytes()
                image = QImage(data, frame.width, frame.height, frame.width * 3, QImage.Format.Format_RGB888).copy()
                if image.isNull():
                    raise ConversionError(f"Could not draw {source.name} in the PDF.")
                scale = min(width / frame.width, height / frame.height)
                drawn_width, drawn_height = frame.width * scale, frame.height * scale
                painter.drawImage(QRectF(
                    (width - drawn_width) / 2, (height - drawn_height) / 2, drawn_width, drawn_height,
                ), image)
                if on_page is not None:
                    on_page(index + 1, len(sources))
        finally:
            painter.end()
            del painter, writer
        _check_cancel(stop_requested)
        if not staged.is_file() or staged.stat().st_size == 0:
            raise ConversionError("The PDF could not be written. Check the available storage.")
        return publish_unique(staged, output_directory, "images", ".pdf", stop_requested)


def export_pdf_pages(
    source: Path,
    output_directory: Path,
    *,
    dpi: int = 144,
    on_page: Callable[[int, int], None] | None = None,
    stop_requested: Callable[[], bool] | None = None,
) -> tuple[Path, ...]:
    """Render one page at a time and publish ordered images after rendering succeeds."""
    if not 72 <= dpi <= 240:
        raise ValueError("Choose a resolution from 72 to 240 DPI.")
    _check_cancel(stop_requested)
    validate_source(source)
    with open_pdf(source) as document:
        pages = document.pageCount()
        sizes = []
        for page in range(pages):
            points = document.pagePointSize(page)
            dimensions = (points.width() * dpi / 72, points.height() * dpi / 72)
            if any(not math.isfinite(value) or value <= 0 or value > 20_000 for value in dimensions):
                raise ConversionError("A page has unsupported dimensions. Try a lower DPI.")
            width, height = (math.ceil(value) for value in dimensions)
            if width * height > MAX_PAGE_PIXELS:
                raise ConversionError("A page exceeds the pixel limit. Try a lower DPI.")
            sizes.append(QSize(width, height))
        if sum(size.width() * size.height() for size in sizes) > MAX_TOTAL_PIXELS:
            raise ConversionError("This export exceeds the total pixel limit. Try a lower DPI or fewer pages.")

        output_directory.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix=".luma-pdf-", dir=output_directory) as temporary:
            staged = []
            for index, size in enumerate(sizes):
                _check_cancel(stop_requested)
                image = document.render(index, size)
                path = Path(temporary) / f"page-{index + 1:03d}.png"
                if image.isNull() or not image.save(str(path)):
                    raise ConversionError(f"Could not export page {index + 1}. Check the PDF and available space.")
                staged.append(path)
                if on_page is not None:
                    on_page(index + 1, pages)
                del image
            _check_cancel(stop_requested)
            return publish_images(staged, output_directory, f"{source.stem}-pages", stop_requested)


def publish_images(
    staged: list[Path], output_directory: Path, stem: str, stop_requested: Callable[[], bool] | None,
) -> tuple[Path, ...]:
    for number in range(1, 10_001):
        suffix = "" if number == 1 else f"-{number}"
        directory = output_directory / f"{stem}{suffix}"
        try:
            directory.mkdir()
        except FileExistsError:
            continue
        published = []
        try:
            for path in staged:
                _check_cancel(stop_requested)
                output = directory / path.name
                with output.open("xb") as destination:
                    published.append(output)
                    with path.open("rb") as stream:
                        while chunk := stream.read(1024 * 1024):
                            _check_cancel(stop_requested)
                            destination.write(chunk)
                path.unlink()
        except BaseException:
            for path in published:
                path.unlink(missing_ok=True)
            with suppress(OSError):
                directory.rmdir()
            raise
        return tuple(published)
    raise ConversionError("Too many exports with this name. Choose another folder.")
