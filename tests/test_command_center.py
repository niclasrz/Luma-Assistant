"""Orb-connected command center and local converter UI checks."""

from threading import Event
from time import monotonic

from PIL import Image
from PySide6.QtCore import QPoint, QRect, QSettings, QSize
from PySide6.QtTest import QTest

from luma.gui.command_center import CommandCenter
from luma.gui.display_options import DisplayOptions
from luma.gui.panel_position import anchored_panel


def test_appearance_controls_persist_in_the_command_center(app, tmp_path, monkeypatch):
    from luma.gui import command_center

    settings = QSettings(str(tmp_path / "preferences.ini"), QSettings.Format.IniFormat)
    monkeypatch.setattr(command_center, "application_settings", lambda: settings)
    center = CommandCenter()
    try:
        center.theme.setCurrentText("Dark")
        assert settings.value("command_center_theme") == "Dark"
        assert not hasattr(center, "expand_button")
        assert not hasattr(center, "opaque") and not hasattr(center, "contrast")
    finally:
        center.close()


def test_system_reduced_transparency_and_increased_contrast_are_respected(app, monkeypatch):
    from luma.gui import command_center

    monkeypatch.setattr(command_center, "system_display_options", lambda: DisplayOptions(True, True, True))
    center = CommandCenter()
    try:
        center.theme.setCurrentText("Light")
        center.present()
        assert center.surface.opaque and not center.surface.native
        assert center.surface.colors.text == "#000000"
    finally:
        center.close()


def test_native_material_is_released_for_opaque_mode_and_panel_hide(app, monkeypatch):
    from luma.gui import command_center

    opened = []

    class Backdrop:
        backend = "NSGlassEffectView"

        def __init__(self, *, dark: bool) -> None:
            self.dark = dark
            self.detached = False
            opened.append(self)

        def set_dark(self, dark: bool) -> None:
            self.dark = dark

        def detach(self) -> None:
            assert not self.detached
            self.detached = True

    monkeypatch.setattr(CommandCenter, "_attach_backdrop", lambda widget: Backdrop(dark=widget._dark))
    monkeypatch.setattr(command_center, "system_display_options", DisplayOptions)
    center = CommandCenter()
    try:
        center.present()
        first = opened[-1]
        assert center.material_backend == "NSGlassEffectView"
        center.theme.setCurrentText("Dark")
        assert first.dark
        monkeypatch.setattr(command_center, 'system_display_options', lambda: DisplayOptions(reduce_transparency=True))
        center._refresh_display_options()
        assert first.detached and center.material_backend == "Qt opaque"
        monkeypatch.setattr(command_center, 'system_display_options', DisplayOptions)
        center._refresh_display_options()
        second = opened[-1]
        assert second is not first and second.dark
        center.close()
        assert second.detached and not center.surface.native
        center.present()
        assert len(opened) == 3 and center.material_backend == "NSGlassEffectView"
    finally:
        center.close()
    assert opened[-1].detached


def test_command_center_contains_integrated_converter(app):
    center = CommandCenter()
    try:
        assert [center.navigation.itemText(index) for index in range(center.navigation.count())] == [
            "Assistant", "Converter", "Calendar", "Settings",
        ]
        center.show_converter()
        assert center.is_selected(center.converter)
        for page in (center.pdf_converter, center.media, center.files, center.cloud, center.privacy):
            center.select(page)
            assert center.is_selected(page)
        deadline = monotonic() + 3
        while center.busy and monotonic() < deadline:
            QTest.qWait(10)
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
        assert center.converter.files.item(0).text() == "img.png"
        assert center.converter.file_count.text() == "1 file selected"
        assert center.converter.options.isHidden()
        center.converter.options_button.click()
        assert not center.converter.options.isHidden()
        assert center.converter.max_mb.value() == 0
    finally:
        center.close()


def test_panel_anchors_on_negative_origin_screen_and_flips_at_bottom():
    preferred = QSize(424, 316)
    area = QRect(-1280, 30, 1280, 740)
    near_top = QRect(-1250, 64, 88, 88)
    near_bottom = QRect(-134, 671, 88, 88)
    below = anchored_panel(near_top, area, preferred)
    above = anchored_panel(near_bottom, area, preferred)
    assert area.contains(below) and below.top() > near_top.bottom()
    assert area.contains(above) and above.bottom() < near_bottom.top()
    assert below.width() == above.width() == 424


def test_panel_resize_persists_without_losing_state(app):
    from PySide6.QtGui import QKeySequence, QShortcut
    from PySide6.QtWidgets import QWidget

    area = QRect(0, 24, 800, 576)
    anchor = QRect(356, 220, 88, 88)
    expanded = anchored_panel(anchor, area, QSize(708, 540))
    assert area.contains(expanded) and not expanded.intersects(anchor)
    parent = QWidget()
    parent.move(QPoint(70, 80))
    parent.resize(88, 88)
    parent.show()
    center = CommandCenter(parent, anchor=parent)
    try:
        center.present()
        assert 380 <= center.width() <= 460
        center.chat.question.setText("Draft question")
        center.resize(QSize(508, 365))
        center.resize_grip.finished.emit()
        assert center.settings.value("command_center_size") == QSize(508, 365)
        assert center.width() == 508
        # Keep this layout test independent of whether the host desktop gives
        # the test process foreground focus.
        escape = next(item for item in center.findChildren(QShortcut) if item.key() == QKeySequence("Escape"))
        escape.activated.emit()
        assert not center.isVisible() and parent.isVisible()
        center.present()
        assert center.chat.question.text() == "Draft question"
    finally:
        center.close()
        parent.close()


def test_empty_assistant_grows_to_show_output_and_collapses_when_cleared(app):
    center = CommandCenter()
    try:
        center.present()
        initial_height = center.height()
        assert center.chat.splitter.isHidden()
        center.chat.show_orb_result("A longer response", recoverable=False)
        assert center.chat.splitter.isVisible() and center.height() > initial_height
        center.chat.clear_orb_result()
        assert center.height() == initial_height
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
