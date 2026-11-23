"""Export PDF pages to PNG using the PDF renderer shipped with Qt."""

import math
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import QSize

from luma.converter.images import ConversionError

MAX_PDF_BYTES = 100_000_000
MAX_PDF_PAGES = 100
MAX_PAGE_PIXELS = 20_000_000
MAX_TOTAL_PIXELS = 200_000_000


def _check_cancel(stop_requested: Callable[[], bool] | None) -> None:
    if stop_requested is not None and stop_requested():
        raise InterruptedError("PDF export cancelled.")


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
    if source.is_symlink() or not source.is_file() or source.suffix.lower() != ".pdf":
        raise ConversionError("Choose an existing PDF file.")
    if source.stat().st_size > MAX_PDF_BYTES:
        raise ConversionError("PDFs up to 100 MB are supported.")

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
        pages = document.pageCount()
        if not 1 <= pages <= MAX_PDF_PAGES:
            raise ConversionError("Export supports PDFs containing 1 to 100 pages.")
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
            return _publish_pages(staged, output_directory, source.stem, stop_requested)
    finally:
        document.close()


def _publish_pages(
    staged: list[Path], output_directory: Path, stem: str, stop_requested: Callable[[], bool] | None,
) -> tuple[Path, ...]:
    for number in range(1, 10_001):
        suffix = "" if number == 1 else f"-{number}"
        directory = output_directory / f"{stem}-pages{suffix}"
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
