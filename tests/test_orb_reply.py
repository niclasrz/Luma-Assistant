"""The response beneath the orb is text only: no card, fill or border, whatever the result."""

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QLabel, QWidget

from luma.gui.orb_reply import OrbReply, OutlineEffect, floating_text_colors
from luma.knowledge import OPEN_METEO_SOURCE, Citation

WEATHER = (
    "Bali, Indonesia · island centre\n"
    "Tomorrow, Wed 2 Dec: Light rain showers, 24 to 31 °C\n"
    "71% chance of rain, 6.4 mm · wind up to 31 km/h, gusts to 52 km/h"
)
RESPONSES = {
    "calculation": "Result: 1234567.89",
    "short": "Opened Converter.",
    "weather": WEATHER,
    "multi_line": "First line\nSecond line\nThird line",
    "long": "Long answer. " * 120,
    "unbroken": "Rindfleischetikettierungsüberwachungsaufgabenübertragungsgesetz" * 2,
}


@pytest.fixture
def reply(app):
    host = QWidget()
    host.move(240, 100)
    anchor = QWidget(host)
    anchor.resize(60, 60)
    host.show()
    surface = OrbReply(host, anchor)
    yield surface
    surface.hide()
    host.close()
    host.deleteLater()


def _render(widget: QWidget) -> QImage:
    image = QImage(widget.size(), QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    widget.render(image, QPoint())
    return image


def _covered(image: QImage) -> float:
    """Share of at least half-opaque pixels: outlined glyphs only, about 0.99 for a card."""
    covered = sum(
        1 for y in range(image.height()) for x in range(image.width()) if image.pixelColor(x, y).alpha() >= 128
    )
    return covered / (image.width() * image.height())


def _least_clear_row(image: QImage) -> float:
    """A surface covers whole rows; text leaves fully transparent pixels in every row."""
    return min(
        sum(1 for x in range(image.width()) if image.pixelColor(x, y).alpha() == 0) / image.width()
        for y in range(image.height())
    )


@pytest.mark.parametrize("kind", sorted(RESPONSES))
@pytest.mark.parametrize("mode", ["Light", "Dark"])
@pytest.mark.parametrize("contrast", [False, True])
def test_every_response_is_drawn_without_a_background(reply, kind, mode, contrast):
    citation = Citation("Open-Meteo · CC BY 4.0", OPEN_METEO_SOURCE)
    reply.present(RESPONSES[kind], mode=mode, high_contrast=contrast, citation=citation)
    image = _render(reply)
    # A card filled the rounded rectangle; only glyphs and their outline may cover pixels now.
    for y in range(image.height()):
        for x in (0, 1, 2, image.width() - 1):
            assert image.pixelColor(x, y).alpha() == 0, (kind, x, y)
    assert _covered(image) < 0.6 and _least_clear_row(image) > 0.08


def test_long_responses_stay_transparent_and_offer_details(reply):
    reply.present(RESPONSES["long"], mode="Dark", high_contrast=False)
    assert reply.details.isVisible() and reply.text.text().endswith("…")
    assert not hasattr(reply, "opaque") and not hasattr(reply, "native")
    image = _render(reply)
    assert _covered(image) < 0.6 and _least_clear_row(image) > 0.08


def test_a_complete_weather_report_is_shown_beneath_the_orb(reply):
    reply.present(WEATHER, mode="Light", high_contrast=False)
    assert reply.text.text() == WEATHER
    assert not reply.details.isVisible()
    assert reply.text.alignment() & Qt.AlignmentFlag.AlignLeft


@pytest.mark.parametrize(("calculation", "expected"), [
    ("20 + 20", "40"), ("300 + 300", "600"), ("20 - 270", "-250"),
    ("25 / 8", "3.125"), ("1250000 + 5000000", "6,250,000"),
])
def test_calculator_uses_the_same_text_style_and_is_centred(app, reply, calculation, expected):
    from luma.core.controller import process_command
    from luma.gui.typography import install_typography

    original_font = app.font()
    try:
        assert install_typography(app)
        reply.present("Opened Converter.", mode="Light", high_contrast=False)
        font, style, line_height = reply.text.font(), reply.text.styleSheet(), reply.text.fontMetrics().lineSpacing()
        status_width = reply.width()
        reply.present(process_command(calculation), mode="Light", high_contrast=False)
        app.processEvents()
        assert reply.text.text() == expected
        assert reply.text.font() == font and reply.text.styleSheet() == style
        assert reply.text.fontMetrics().lineSpacing() == line_height
        assert reply.width() < status_width < 382
        assert reply.text.alignment() & Qt.AlignmentFlag.AlignHCenter
        text_middle = reply.text.mapToGlobal(reply.text.rect().center())
        orb_middle = reply.anchor.mapToGlobal(reply.anchor.rect().center())
        assert abs(text_middle.x() - orb_middle.x()) <= 2
    finally:
        app.setFont(original_font)


def test_long_answers_keep_as_many_whole_lines_as_fit(reply):
    lines = [f"Line {number} of a longer answer with enough words to read." for number in range(1, 30)]
    reply.present("\n".join(lines), mode="Light", high_contrast=False)
    shown = reply.text.text()
    assert shown.startswith("Line 1 of") and shown.endswith("…") and "Line 8 of" in shown
    assert reply.details.isVisible()


@pytest.mark.parametrize(("dark", "contrast"), [(False, False), (True, False), (False, True), (True, True)])
def test_text_and_outline_contrast_with_each_other(dark, contrast):
    text, halo, _width = floating_text_colors(dark=dark, high_contrast=contrast, reduce_transparency=False)
    assert (text.lightness() > 200) == dark and (halo.lightness() < 60) == dark
    assert abs(text.lightness() - halo.lightness()) > 180
    if contrast:
        assert text in (QColor("#000000"), QColor("#ffffff")) and halo.alpha() == 255


def test_reduced_transparency_strengthens_the_outline_instead_of_adding_a_card():
    _, normal, normal_width = floating_text_colors(dark=True, high_contrast=False, reduce_transparency=False)
    _, reduced, reduced_width = floating_text_colors(dark=True, high_contrast=False, reduce_transparency=True)
    assert reduced.alpha() == 255 > normal.alpha() and reduced_width >= normal_width


def test_text_and_controls_carry_the_contrast_outline(reply):
    reply.present("Opened Converter.", mode="Dark", high_contrast=False,
                  citation=Citation("Open-Meteo · CC BY 4.0", OPEN_METEO_SOURCE))
    for widget in (reply.text, reply.details, reply.source):
        assert isinstance(widget.graphicsEffect(), OutlineEffect)
    # A short source names itself on the button; that is the weather's attribution.
    assert reply.source.isVisible() and reply.source.text() == "Open-Meteo · CC BY 4.0"


def test_status_line_beneath_the_orb_uses_the_same_adaptive_text(app):
    from luma.gui.orb_reply import style_floating_text

    label = QLabel("Checking the weather…")
    style_floating_text(label, dark=False, high_contrast=False, reduce_transparency=False)
    effect = label.graphicsEffect()
    assert isinstance(effect, OutlineEffect)
    assert "background: transparent" in label.styleSheet()
    assert floating_text_colors(dark=False, high_contrast=False, reduce_transparency=False)[0].name() in (
        label.styleSheet())
