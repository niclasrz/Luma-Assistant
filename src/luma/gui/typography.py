"""Application typography and packaged Geist font registration."""

from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QApplication

from luma.paths import resource_path

TITLE_PT = 20
HEADING_PT = 14
BODY_PT = 12
RESULT_PT = 24


def install_typography(app: QApplication) -> bool:
    for style in ("Regular", "SemiBold", "Bold"):
        font = QFontDatabase.addApplicationFont(str(resource_path("assets", "geist", f"Geist-{style}.ttf")))
        if font < 0 or "Geist" not in QFontDatabase.applicationFontFamilies(font):
            return False
    preferred = app.font()
    preferred.setFamilies(["Geist", preferred.family()])
    preferred.setPointSizeF(max(BODY_PT, preferred.pointSizeF()))
    app.setFont(preferred)
    return True
