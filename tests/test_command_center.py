"""Full-size command center and local converter UI smoke checks."""

import pytest

from PySide6.QtWidgets import QApplication

from luma.gui.command_center import CommandCenter


@pytest.fixture
def app():
    instance = QApplication.instance()
    return instance if instance is not None else QApplication([])


def test_command_center_contains_integrated_converter(app):
    center = CommandCenter()
    try:
        assert center.tabs.count() == 2
        center.show_converter()
        assert center.tabs.currentWidget() is center.converter
        assert not center.busy
    finally:
        center.close()


def test_converter_panel_accepts_files_without_converting(app, tmp_path):
    from PIL import Image

    source = tmp_path / "img.png"
    Image.new("RGB", (12, 12), "blue").save(source)
    center = CommandCenter()
    try:
        center.converter.add_files([source, source])
        assert center.converter.files.count() == 1
        assert center.converter.max_mb.value() == 0
    finally:
        center.close()
