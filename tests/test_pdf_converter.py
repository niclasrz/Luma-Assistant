import pytest
from PIL import Image
from PySide6.QtCore import QMarginsF, QSizeF
from PySide6.QtGui import QColor, QPageLayout, QPageSize, QPainter, QPdfWriter

from luma.converter import pdf_tools
from luma.converter.executables import installed_executable
from luma.converter.images import ConversionError
from luma.converter.pdf import export_pdf_pages, images_to_pdf
from luma.documents import read_document
from scripts.release.smoke_pdf import write_searchable_pdf


@pytest.fixture
def sample_pdf(app, tmp_path):
    path = tmp_path / "pages.pdf"
    writer = QPdfWriter(str(path))
    writer.setResolution(72)
    writer.setPageSize(QPageSize(QSizeF(120, 80), QPageSize.Unit.Point))
    writer.setPageMargins(QMarginsF(), QPageLayout.Unit.Point)
    painter = QPainter(writer)
    assert painter.isActive()
    try:
        painter.fillRect(0, 0, 120, 80, QColor("red"))
        assert writer.newPage()
        painter.fillRect(0, 0, 120, 80, QColor("blue"))
    finally:
        painter.end()
    return path


def test_pdf_export_renders_pages_in_order_and_uses_unique_folder(sample_pdf, tmp_path):
    original = sample_pdf.read_bytes()
    progress = []
    outputs = export_pdf_pages(sample_pdf, tmp_path, on_page=lambda page, total: progress.append((page, total)))
    assert [path.name for path in outputs] == ["page-001.png", "page-002.png"]
    for path, color in zip(outputs, [(255, 0, 0), (0, 0, 255)], strict=True):
        with Image.open(path) as image:
            assert image.size == (240, 160)
            assert image.convert("RGB").getpixel((120, 80)) == color
    assert progress == [(1, 2), (2, 2)]
    second = export_pdf_pages(sample_pdf, tmp_path, dpi=72)
    assert second[0].parent != outputs[0].parent
    assert sample_pdf.read_bytes() == original


def test_pdf_export_does_not_publish_partial_results_when_cancelled(sample_pdf, tmp_path):
    cancelled = False

    def stop_after_first(page, _total):
        nonlocal cancelled
        assert page == 1
        cancelled = True

    with pytest.raises(InterruptedError):
        export_pdf_pages(
            sample_pdf, tmp_path, on_page=stop_after_first, stop_requested=lambda: cancelled,
        )
    assert list(tmp_path.iterdir()) == [sample_pdf]


def test_pdf_export_rejects_malformed_input(app, tmp_path):
    path = tmp_path / "broken.pdf"
    path.write_bytes(b"not a PDF")
    with pytest.raises(ConversionError, match="could not read"):
        export_pdf_pages(path, tmp_path)
    assert list(tmp_path.iterdir()) == [path]


def test_images_to_pdf_preserves_order_and_originals(app, tmp_path):
    paths = [tmp_path / "red.png", tmp_path / "blue.png"]
    for path, color in zip(paths, ("red", "blue"), strict=True):
        Image.new("RGB", (160, 60), color).save(path)
    originals = [path.read_bytes() for path in paths]
    progress = []
    pdf = images_to_pdf(paths, tmp_path, on_page=lambda page, total: progress.append((page, total)))
    assert progress == [(1, 2), (2, 2)]
    assert [path.read_bytes() for path in paths] == originals
    outputs = export_pdf_pages(pdf, tmp_path, dpi=72)
    assert len(outputs) == 2
    for output, expected_channel in zip(outputs, (0, 2), strict=True):
        with Image.open(output) as page:
            assert page.width < page.height
            pixel = page.convert("RGB").getpixel((page.width // 2, page.height // 2))
            assert isinstance(pixel, tuple) and pixel[expected_channel] > 240
            assert max(color for index, color in enumerate(pixel) if index != expected_channel) < 20


def test_cancelled_image_combination_leaves_existing_pdf_in_place(app, tmp_path):
    source = tmp_path / "source.png"
    Image.new("RGB", (20, 20), "green").save(source)
    previous = tmp_path / "images-converted.pdf"
    previous.write_bytes(b"previous export")
    cancelled = False

    def stop_after_first(page, _total):
        nonlocal cancelled
        assert page == 1
        cancelled = True

    with pytest.raises(InterruptedError):
        images_to_pdf([source, source], tmp_path, on_page=stop_after_first, stop_requested=lambda: cancelled)
    assert set(tmp_path.iterdir()) == {source, previous}
    assert previous.read_bytes() == b"previous export"


def test_optimize_pdf_keeps_searchable_text_and_original(app, tmp_path):
    if installed_executable("qpdf") is None:
        pytest.skip("qpdf is unavailable")
    source = tmp_path / "@searchable.pdf"
    write_searchable_pdf(source, tuple(f"Sample page {number}" for number in range(1, 41)))
    original = source.read_bytes()
    result, before, after = pdf_tools.optimize_pdf(source, tmp_path / "exports")
    assert before == len(original)
    assert 0 < after == result.stat().st_size < before
    assert read_document(source) == read_document(result)
    assert source.read_bytes() == original


def test_extract_embedded_images_in_page_order(app, tmp_path):
    if installed_executable("pdfimages") is None:
        pytest.skip("pdfimages is unavailable")
    inputs = [tmp_path / "red.png", tmp_path / "blue.png"]
    for path, color in zip(inputs, ("red", "blue"), strict=True):
        Image.new("RGB", (21, 13), color).save(path)
    original = images_to_pdf(inputs, tmp_path)
    snapshot = original.read_bytes()
    outputs = pdf_tools.extract_pdf_images(original, tmp_path)
    assert len(outputs) == 2
    for output, channel in zip(outputs, (0, 2), strict=True):
        with Image.open(output) as extracted:
            assert extracted.size == (21, 13)
            pixel = extracted.convert("RGB").getpixel((10, 6))
            assert isinstance(pixel, tuple) and pixel[channel] > 245
    assert original.read_bytes() == snapshot


def test_embedded_image_dimensions_are_bounded_before_extraction(tmp_path):
    report = tmp_path / "info.txt"
    report.write_text(
        "page num type width height color comp bpc enc interp object ID x-ppi y-ppi size ratio\n"
        "-------------------------------------------------------------------------------\n"
        "1 0 image 20001 20001 rgb 3 8 image no 7 0 72 72 1K 1%\n",
        encoding="ascii",
    )
    with pytest.raises(ConversionError, match="supported dimensions"):
        pdf_tools._image_count(report, 1)


def test_pdf_tools_report_missing_executables_and_do_not_export(app, sample_pdf, tmp_path, monkeypatch):
    monkeypatch.setattr(pdf_tools, "installed_executable", lambda _name: None)
    with pytest.raises(ConversionError, match="Install qpdf"):
        pdf_tools.optimize_pdf(sample_pdf, tmp_path)
    with pytest.raises(ConversionError, match="Install pdfimages"):
        pdf_tools.extract_pdf_images(sample_pdf, tmp_path)
    assert list(tmp_path.iterdir()) == [sample_pdf]
