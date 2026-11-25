"""Full-size command center and local converter UI smoke checks."""

from threading import Event
from time import monotonic

from PIL import Image
from PySide6.QtCore import QSettings
from PySide6.QtTest import QTest

from luma.gui.command_center import CommandCenter


def test_appearance_controls_persist_in_the_command_center(app, tmp_path, monkeypatch):
    from luma.gui import command_center

    settings = QSettings(str(tmp_path / "preferences.ini"), QSettings.Format.IniFormat)
    monkeypatch.setattr(command_center, "application_settings", lambda: settings)
    center = CommandCenter()
    try:
        center.theme.setCurrentText("Dark")
        center.opaque.setChecked(True)
        center.contrast.setChecked(True)
        assert "#ffd45d" in center.styleSheet()
        assert settings.value("command_center_theme") == "Dark"
        assert settings.value("command_center_opaque", type=bool) is True
        assert settings.value("command_center_contrast", type=bool) is True
    finally:
        center.close()


def test_command_center_contains_integrated_converter(app):
    center = CommandCenter()
    try:
        assert [center.tabs.tabText(index) for index in range(center.tabs.count())] == [
            "Assistant", "Converter", "PDF", "Media", "Files", "Calendar", "Automations", "Privacy",
            "Integrations", "Settings",
        ]
        center.show_converter()
        assert center.tabs.currentWidget() is center.converter
        assert not center.busy
    finally:
        center.close()


def test_converter_panel_accepts_files_without_converting(app, tmp_path):
    source = tmp_path / "img.png"
    Image.new("RGB", (12, 12), "blue").save(source)
    center = CommandCenter()
    try:
        center.converter.add_files([source, source])
        assert center.converter.files.count() == 1
        assert center.converter.max_mb.value() == 0
    finally:
        center.close()


def test_quit_cancels_chat_and_remaining_images_then_closes(app, tmp_path, monkeypatch):
    from luma.gui import chat_panel, converter
    from luma.gui import window as desktop
    from luma.gui.window_settings import WindowSettings
    from luma.paths import database_path
    from luma.search.catalog import save_folders

    settings = QSettings(str(tmp_path / "preferences.ini"), QSettings.Format.IniFormat)
    monkeypatch.setattr(desktop, "WindowSettings", lambda: WindowSettings(settings))
    save_folders(database_path(), [], mode="custom")
    window = desktop.LumaWindow()
    window.show()
    window._show_command_center()
    center = window._command_center
    assert center is not None

    release = Event()
    chat_started, conversion_started = Event(), Event()
    actual_convert = converter.convert_image
    def slow_reply(*_args, **_kwargs):
        chat_started.set()
        assert release.wait(5)
        return "A late response"

    def slow_conversion(*args, **kwargs):
        conversion_started.set()
        assert release.wait(5)
        return actual_convert(*args, **kwargs)

    monkeypatch.setattr(chat_panel, "local_chat_reply", slow_reply)
    monkeypatch.setattr(converter, "convert_image", slow_conversion)
    sources = [tmp_path / "one.png", tmp_path / "two.png"]
    for path in sources:
        Image.new("RGB", (12, 12), "blue").save(path)
    exports = tmp_path / "exports"

    center.chat.question.setText("Ask Luma")
    center.chat.send_button.click()
    center.converter.add_files(sources)
    center.converter.folder.setText(str(exports))
    center.converter.format.setCurrentText("PNG")
    center.converter.convert_button.click()
    chat_job, conversion_job = center.chat.worker, center.converter.worker
    assert chat_job is not None and conversion_job is not None
    try:
        assert chat_started.wait(2) and conversion_started.wait(2)
        window._quit_luma()
        assert window._closing and center.busy
        assert window.isVisible()
    finally:
        release.set()
        assert chat_job.wait(5000) and conversion_job.wait(5000)
        deadline = monotonic() + 5
        while (window.isVisible() or center.isVisible()) and monotonic() < deadline:
            QTest.qWait(20)

    assert not window.isVisible() and not center.isVisible()
    assert not center.busy
    assert not list(exports.glob("*-converted.png"))
    identifier = center.chat.active_id
    assert identifier is not None
    assert [message.role for message in center.chat.store.messages(identifier)] == ["user"]
