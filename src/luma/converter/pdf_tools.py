"""Local PDF optimization and embedded-image extraction."""

import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import BinaryIO

from luma.converter.executables import installed_executable
from luma.converter.images import ConversionError, publish_unique
from luma.converter.pdf import (
    MAX_PAGE_PIXELS,
    MAX_PDF_BYTES,
    open_pdf,
    publish_images,
    validate_source,
)

MAX_IMAGES = 200
MAX_EMBEDDED_PIXELS = 100_000_000
MAX_EXTRACTION_BYTES = 420_000_000
PDF_TOOL_SECONDS = 90


def _check_cancel(stop_requested: Callable[[], bool] | None) -> None:
    if stop_requested is not None and stop_requested():
        raise InterruptedError("PDF operation cancelled.")


def _snapshot(source: Path, staged: Path, stop_requested: Callable[[], bool] | None) -> tuple[int, int]:
    validate_source(source)
    size = 0
    with source.open("rb") as input_stream, staged.open("xb") as copy:
        while chunk := input_stream.read(1024 * 1024):
            _check_cancel(stop_requested)
            size += len(chunk)
            if size > MAX_PDF_BYTES:
                raise ConversionError("Choose a PDF up to 100 MB.")
            copy.write(chunk)
    with open_pdf(staged) as document:
        return size, document.pageCount()


def _run(
    name: str, args: list[str], staging: Path, *, stdout: BinaryIO | int = subprocess.DEVNULL,
    output_bytes: Callable[[], int], byte_limit: int, stop_requested: Callable[[], bool] | None,
) -> None:
    _check_cancel(stop_requested)
    executable = installed_executable(name)
    if executable is None:
        raise ConversionError(f"Install {name} and add it to PATH to use this PDF option.")
    deadline = time.monotonic() + PDF_TOOL_SECONDS
    with subprocess.Popen(
        [str(executable), *args], cwd=staging, stdin=subprocess.DEVNULL, stdout=stdout,
        stderr=subprocess.DEVNULL, env={**os.environ, "LC_ALL": "C"},
        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
    ) as process:
        try:
            while process.poll() is None:
                _check_cancel(stop_requested)
                if time.monotonic() >= deadline:
                    raise ConversionError("The PDF utility exceeded 90 seconds.")
                if output_bytes() > byte_limit:
                    raise ConversionError("The PDF operation exceeded the output size limit.")
                try:
                    process.wait(timeout=0.1)
                except subprocess.TimeoutExpired:
                    continue
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        _check_cancel(stop_requested)
        if output_bytes() > byte_limit:
            raise ConversionError("The PDF operation exceeded the output size limit.")
        if process.returncode != 0:
            raise ConversionError(f"{name} could not process this PDF without errors or warnings.")


def _file_size(path: Path) -> int:
    try:
        return path.stat().st_size
    except FileNotFoundError:
        return 0


def optimize_pdf(
    source: Path, output_directory: Path, *, stop_requested: Callable[[], bool] | None = None,
) -> tuple[Path, int, int]:
    """Compress PDF objects and raw streams without downsampling images or rasterizing pages."""
    _check_cancel(stop_requested)
    output_directory.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".luma-pdf-", dir=output_directory) as temporary:
        staging = Path(temporary)
        staged_source = staging / "source.pdf"
        size, pages = _snapshot(source, staged_source, stop_requested)
        output = staging / "optimized.pdf"
        _run(
            "qpdf", ["--object-streams=generate", "--decode-level=none", "--compress-streams=y",
                      staged_source.name, output.name], staging,
            output_bytes=lambda: _file_size(output), byte_limit=MAX_PDF_BYTES, stop_requested=stop_requested,
        )
        result_size = _file_size(output)
        if result_size >= size:
            raise ConversionError("The optimized copy would not be smaller. No file was exported.")
        with open_pdf(output) as document:
            if document.pageCount() != pages:
                raise ConversionError("The optimized copy did not retain all pages.")
        return publish_unique(output, output_directory, source.stem, ".pdf", stop_requested), size, result_size


def _image_count(listing: Path, pages: int) -> int:
    lines = listing.read_text(encoding="ascii").splitlines()
    if len(lines) < 2 or lines[0].split()[:5] != ["page", "num", "type", "width", "height"]:
        raise ConversionError("The installed pdfimages did not report image sizes.")
    entries = [line.split() for line in lines[2:] if line.strip()]
    if not entries:
        raise ConversionError("This PDF has no embedded images.")
    if len(entries) > MAX_IMAGES:
        raise ConversionError("This PDF exceeds the limit of 200 embedded images.")
    pixels = 0
    for fields in entries:
        try:
            page, width, height = int(fields[0]), int(fields[3]), int(fields[4])
        except (ValueError, IndexError) as error:
            raise ConversionError("The installed pdfimages reported invalid image sizes.") from error
        if not 1 <= page <= pages or width <= 0 or height <= 0 or width * height > MAX_PAGE_PIXELS:
            raise ConversionError("An embedded image exceeds the supported dimensions.")
        pixels += width * height
    if pixels > MAX_EMBEDDED_PIXELS:
        raise ConversionError("The embedded images exceed the total pixel budget.")
    return len(entries)


def extract_pdf_images(
    source: Path, output_directory: Path, *, stop_requested: Callable[[], bool] | None = None,
) -> tuple[Path, ...]:
    """Extract embedded images and masks as PNGs in PDF page order."""
    _check_cancel(stop_requested)
    output_directory.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".luma-pdf-", dir=output_directory) as temporary:
        staging = Path(temporary)
        staged_source = staging / "source.pdf"
        _size, pages = _snapshot(source, staged_source, stop_requested)
        listing = staging / "images.txt"
        with listing.open("wb") as listing_stream:
            _run(
                "pdfimages", ["-list", staged_source.name], staging, stdout=listing_stream,
                output_bytes=lambda: _file_size(listing), byte_limit=100_000, stop_requested=stop_requested,
            )
        expected = _image_count(listing, pages)
        images = staging / "images"
        images.mkdir()
        _run(
            "pdfimages", ["-png", "-p", staged_source.name, "images/embedded"], staging,
            output_bytes=lambda: sum(_file_size(path) for path in images.iterdir()),
            byte_limit=MAX_EXTRACTION_BYTES, stop_requested=stop_requested,
        )
        files = sorted(images.glob("embedded-*.png"))
        if len(files) != expected or any(not _file_size(path) or path.is_symlink() for path in files):
            raise ConversionError("The PDF utility did not extract all embedded images.")
        return publish_images(files, output_directory, f"{source.stem}-images", stop_requested)
