from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image, ImageDraw, ImageFont
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFileDialog, QMessageBox

from luma.core.command import Intent
from luma.core.controller import process_command
from luma.gui import screen_panel
from luma.gui.command_center import CommandCenter
from luma.integrations import cloud_ai
from luma.nlu.router import route_command
from luma.paths import resource_path
from luma.screen import ScreenError, opaque_rgb, open_image, recognize
from luma.screen.vision import ApprovedImageRequest, vision_image

ENGLISH = "Project status: The quick brown fox."
GERMAN = "Überprüfung abgeschlossen. Grüße aus Zürich."


@pytest.fixture
def screenshot():
    with Image.new("RGB", (1550, 450), "white") as image:
        font = ImageFont.truetype(str(resource_path("assets", "geist", "Geist-Regular.ttf")), 54)
        draw = ImageDraw.Draw(image)
        draw.text((64, 60), ENGLISH, fill="black", font=font)
        draw.text((64, 214), GERMAN, fill="black", font=font)
        yield image


def test_native_ocr_reference_screenshot_english_and_german(screenshot):
    from os import environ
    from sys import platform

    if platform == "win32" and not environ.get("LUMA_TEST_SCREEN_OCR"):
        from luma.screen.windows import _tesseract

        try:
            _tesseract()
        except ScreenError as error:
            pytest.skip(str(error))
    if platform not in {"win32", "darwin"}:
        pytest.skip("Offline OCR is supported on macOS and Windows")
    text, truncated = recognize(screenshot, "en-de", lambda: False)
    assert ENGLISH in text and GERMAN in text
    assert not truncated


@pytest.mark.parametrize(("command", "mode"), [
    ("Luma, extract the text from this screenshot.", "extract"),
    ("Hey Luma, explain what’s on my screen.", "visual"),
    ("Summarize the text in this selected area.", "summarize"),
])
def test_commands_route_before_chat_without_capture(command, mode):
    assert route_command(command).intent is Intent.SCREEN
    opened = Mock()
    reply = process_command(command, on_tool_opened=opened)
    opened.assert_called_once_with(f"screen-{mode}")
    assert "Choose a screen source" in reply


@pytest.mark.parametrize(("size", "region", "expected"), [
    ((100, 60), (0.2, 0.25, 0.8, 0.75), (20, 15, 80, 45)),
    ((200, 120), (0.2, 0.25, 0.8, 0.75), (40, 30, 160, 90)),
    ((300, 600), (0.0, 0.5, 1.0, 1.0), (0, 300, 300, 600)),
    ((1920, 1080), (-0.001, 0.0, 1.004, 1.0), (0, 0, 1920, 1080)),
])
def test_source_local_crop_handles_different_scales_and_rotation(size, region, expected):
    assert screen_panel.crop_box(size, region) == expected


def test_picker_denial_cancel_and_late_frame_do_not_trigger_ocr(app, monkeypatch):
    adapter, start, engine = Mock(), Mock(), Mock()
    start.side_effect = ScreenError("Screen permission denied.")
    monkeypatch.setattr(screen_panel, "start_capture", start)
    monkeypatch.setattr(screen_panel, "recognize", engine)
    center = CommandCenter()
    try:
        center.open_tool("screen-extract")
        panel = center.screen_panel
        assert panel is not None
        start.assert_not_called()
        panel.capture.click()
        assert panel.status.text() == "Screen permission denied." and not panel.busy
        start.side_effect = None
        start.return_value = adapter
        panel.capture.click()
        callback = start.call_args.args[1]
        panel.cancel.click()
        adapter.cancel.assert_called_once()
        frame = Image.new("RGB", (64, 32), "blue")
        callback(frame, "")
        QTest.qWait(35)
        assert panel._image is None and not panel.busy
        with pytest.raises(ValueError):
            frame.getpixel((0, 0))
        engine.assert_not_called()
        assert center.navigation.count() == 4
    finally:
        center.close()


def wait_worker(center):
    for _ in range(250):
        QTest.qWait(10)
        if not center.busy:
            return
    pytest.fail("Screen worker did not finish")


def test_region_ocr_summarize_explicit_copy_save_and_dismiss(app, monkeypatch, tmp_path, screenshot):
    review = []

    def ocr(image, language, _cancelled):
        review.append((image.size, language))
        return f"{ENGLISH}\n{GERMAN}", False

    summarizer = Mock(return_value="The status check is complete.")
    clipboard = Mock()
    monkeypatch.setattr(screen_panel, "recognize", ocr)
    monkeypatch.setattr(screen_panel, "summarize", summarizer)
    monkeypatch.setattr(screen_panel, "QGuiApplication", SimpleNamespace(clipboard=lambda: clipboard))
    destination = tmp_path / "result.txt"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(destination), ""))
    center = CommandCenter()
    try:
        center.open_tool("screen-summarize")
        panel = center.screen_panel
        assert panel is not None
        panel._adopt(screenshot.copy())
        panel.preview.region = (0.0, 0.0, 0.5, 1.0)
        panel.extract.click()
        wait_worker(center)
        assert review == [((775, 450), "en-de")]
        assert panel._image is None and panel.preview.pixmap.isNull()
        assert panel.output.toPlainText() == "The status check is complete."
        assert "Based on extracted text" in panel.status.text()
        summarizer.assert_called_once()
        clipboard.setText.assert_not_called()
        assert not destination.exists()
        panel.copy.click()
        clipboard.setText.assert_called_once_with(f"{ENGLISH}\n{GERMAN}")
        panel.save.click()
        assert destination.read_text(encoding="utf-8") == f"{ENGLISH}\n{GERMAN}"
        center.dismiss_screen()
        assert panel.output.toPlainText() == "" and panel._text == ""
    finally:
        center.close()


def test_cancelled_worker_releases_image_and_drops_stale_text(app, monkeypatch):
    started, finish = Event(), Event()

    def ocr(_image, _language, cancelled):
        started.set()
        finish.wait(3)
        assert cancelled()
        return "late text", False

    monkeypatch.setattr(screen_panel, "recognize", ocr)
    center = CommandCenter()
    try:
        center.open_tool("screen-extract")
        panel = center.screen_panel
        assert panel is not None
        panel._adopt(Image.new("RGB", (64, 32), "white"))
        panel.extract.click()
        assert started.wait(2)
        center.cancel_jobs()
        finish.set()
        wait_worker(center)
        assert not panel.output.toPlainText() and panel._image is None
    finally:
        finish.set()
        center.close()


def test_empty_ocr_does_not_start_ai(app, monkeypatch):
    monkeypatch.setattr(screen_panel, "recognize", lambda *_: ("", False))
    model = Mock()
    monkeypatch.setattr(screen_panel, "summarize", model)
    center = CommandCenter()
    try:
        center.open_tool("screen-summarize")
        panel = center.screen_panel
        assert panel is not None
        panel._adopt(Image.new("RGB", (64, 32), "white"))
        panel.extract.click()
        wait_worker(center)
        model.assert_not_called()
        assert panel.status.text() == "No readable text found."
    finally:
        center.close()


def test_invalid_screenshot_does_not_stage_content(tmp_path: Path):
    path = tmp_path / "image.png"
    path.write_bytes(b"not a PNG")
    with pytest.raises(ScreenError, match="unsupported"):
        open_image(path)


def test_transparent_pixels_cannot_reveal_hidden_rgb():
    with Image.new("RGBA", (2, 2), (255, 160, 80, 0)) as original, opaque_rgb(original) as result:
        assert result.getbbox() is None


def test_cloud_approval_is_per_request_and_transmits_only_confirmed_crop(app, monkeypatch):
    requests = Mock(return_value=cloud_ai.CloudReply("A blue image.", None, None))
    monkeypatch.setattr("luma.screen.vision.reply_to_image", requests)
    center = CommandCenter()
    try:
        center.open_tool("screen-visual")
        panel = center.screen_panel
        assert panel is not None
        panel.settings.setValue("screen/cloud_provider", "OPENAI")
        panel.settings.setValue("screen/cloud_model", "image-model-fixture")
        panel._adopt(Image.new("RGB", (64, 32), "blue"))
        assert panel.analyze.isHidden()
        panel.preview.region = (0.0, 0.0, 0.5, 1.0)
        monkeypatch.setattr(QMessageBox, "exec", lambda _: QMessageBox.StandardButton.No)
        panel.cloud.click()
        requests.assert_not_called()
        monkeypatch.setattr(QMessageBox, "exec", lambda _: QMessageBox.StandardButton.Yes)
        panel.cloud.click()
        wait_worker(center)
        requests.assert_called_once()
        with Image.new("RGB", (32, 32), "blue") as expected:
            assert requests.call_args.args[1] == vision_image(expected)
        assert "OpenAI visual analysis" in panel.status.text()
        assert panel._image is None
        panel.cloud.click()
        requests.assert_called_once()
    finally:
        center.close()


@pytest.mark.parametrize("provider", list(cloud_ai.CloudProvider))
def test_approved_request_pins_provider_and_image_bytes(monkeypatch, provider):
    config = cloud_ai.CloudConfig(provider, "vision-model")
    transport = Mock(return_value={
        "output": [{"type": "message", "content": [{"type": "output_text", "text": "approved"}]}],
        "content": [{"type": "text", "text": "approved"}],
    })
    monkeypatch.setattr(cloud_ai, "request_object", transport)
    monkeypatch.setattr(cloud_ai, "read_secret", lambda _: "synthetic-test-key")
    with Image.new("RGB", (12, 12), "blue") as fixture:
        upload = ApprovedImageRequest(config, vision_image(fixture))
    assert upload.send(lambda: False) == "approved"
    with pytest.raises(ScreenError, match="Approve"):
        upload.send(lambda: False)
    transport.assert_called_once()
