import pytest
from PIL import Image
from PySide6.QtCore import QMarginsF, QSizeF
from PySide6.QtGui import QColor, QPageLayout, QPageSize, QPainter, QPdfWriter

from luma.converter.images import ConversionError
from luma.converter.pdf import export_pdf_pages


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
