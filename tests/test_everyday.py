import os
import sys
import wave
from pathlib import Path
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PIL import Image

from luma.ai.chat import local_chat_reply
from luma.converter import media
from luma.converter.detect import UnsupportedFile, detect, dialog_filter, image_suffixes
from luma.converter.images import available_output_formats, convert_image
from luma.core.command import Intent
from luma.diagnostics import Request
from luma.diagnostics import parse as diagnostic
from luma.memory.conversations import Message
from luma.nlu.router import route_command
from luma.web.search import Lookup, Need, follow_up, plan_lookup


def write_wav(path: Path) -> Path:
    with wave.open(str(path), "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(8000)
        stream.writeframes(b"\x00\x00" * 800)
    return path


def test_detection_reads_content_instead_of_trusting_extensions(tmp_path):
    misnamed = tmp_path / "photo.jpg"
    Image.new("RGB", (4, 4), "red").save(misnamed, format="PNG")
    assert detect(misnamed).name == "PNG image"
    heic = tmp_path / "IMG_0001.jpg"
    heic.write_bytes(b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic" + b"\x00" * 32)
    assert detect(heic).heif
    movie = tmp_path / "clip.bin"
    movie.write_bytes(b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2" + b"\x00" * 32)
    assert (detect(movie).category, detect(movie).video, detect(movie).demuxer) == ("media", True, "mov")
    voice = tmp_path / "memo.m4a"
    voice.write_bytes(b"\x00\x00\x00\x18ftypM4A \x00\x00\x00\x00M4A isom" + b"\x00" * 32)
    assert (detect(voice).category, detect(voice).video) == ("media", False)
    assert detect(write_wav(tmp_path / "speech.data")).demuxer == "wav"
    pdf = tmp_path / "scan"
    Image.new("RGB", (4, 4)).save(pdf, format="PDF")
    assert detect(pdf).category == "pdf"
    (tmp_path / "notes.md").write_text("# Notes\n", encoding="utf-8")
    assert detect(tmp_path / "notes.md").category == "document"
    (tmp_path / "logo.svg").write_text('<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg"/>')
    assert detect(tmp_path / "logo.svg").svg


@pytest.mark.parametrize(("name", "content", "message"), [
    ("archive.zip", b"PK\x03\x04" + b"\x00" * 40, "Choose an image, PDF, audio or video file"),
    ("empty.png", b"", "is empty"),
    ("random.bin", bytes(range(256)), "not a supported format"),
])
def test_unsupported_files_get_actionable_errors(tmp_path, name, content, message):
    path = tmp_path / name
    path.write_bytes(content)
    with pytest.raises(UnsupportedFile, match=message):
        detect(path)


@pytest.mark.skipif(sys.platform == "win32", reason="Creating symlinks needs extra rights on Windows")
def test_symlinks_and_folders_are_not_converted(tmp_path):
    target = write_wav(tmp_path / "a.wav")
    link = tmp_path / "link.wav"
    link.symlink_to(target)
    with pytest.raises(UnsupportedFile, match="not a regular file"):
        detect(link)
    with pytest.raises(UnsupportedFile, match="not a regular file"):
        detect(tmp_path)


def test_misnamed_heic_still_converts(tmp_path):
    if "HEIC" not in available_output_formats():
        pytest.skip("No local HEIC encoder")
    source = convert_image(_png(tmp_path), tmp_path / "heic", "HEIC").output
    renamed = source.with_suffix(".jpg")
    source.rename(renamed)
    result = convert_image(renamed, tmp_path / "out", "PNG")
    assert result.output.suffix == ".png" and (result.width, result.height) == (12, 8)


def _png(tmp_path: Path) -> Path:
    path = tmp_path / "source.png"
    Image.new("RGB", (12, 8), "blue").save(path)
    return path


def test_pdf_named_as_image_is_refused_with_its_real_type(tmp_path):
    fake = tmp_path / "page.png"
    Image.new("RGB", (4, 4)).save(fake, format="PDF")
    with pytest.raises(Exception, match="is a PDF document, not an image"):
        convert_image(fake, tmp_path / "out", "PNG")


def test_file_dialogs_keep_specific_filters_and_add_all_files():
    suffixes = image_suffixes()
    assert {".png", ".jpg", ".heic", ".svg", ".tiff"} <= set(suffixes)
    assert dialog_filter("PDF files", (".pdf",)) == "PDF files (*.pdf);;All files (*)"


def test_media_demuxer_follows_content(tmp_path):
    assert media.source_demuxer(write_wav(tmp_path / "recording.mp3")) == "wav"
    document = tmp_path / "song.mp3"
    Image.new("RGB", (4, 4)).save(document, format="PDF")
    assert media.source_demuxer(document) is None
    with pytest.raises(media.ConversionError, match="supported format"):
        media.convert_media(Path("ffmpeg"), document, tmp_path, media.MediaOptions(media.FORMATS[0]))


@pytest.mark.parametrize(("text", "intent", "target"), [
    ("Convert this image to HEIC.", Intent.CONVERT, "image:HEIC:"),
    ("Convert this PDF into PNG images.", Intent.CONVERT, "pdf:PNG:"),
    ("convert holiday.heic to jpeg", Intent.CONVERT, "image:JPEG:holiday.heic"),
    ("Convert the quarterly report PDF into PNG images", Intent.CONVERT, "pdf:PNG:quarterly report"),
    ("Konvertiere das Video in MP3", Intent.CONVERT, "media:MP3:"),
    ("Wandle dieses Bild in HEIC um", Intent.CONVERT, "image:HEIC:"),
    ("turn these photos into a PDF", Intent.CONVERT, "image:PDF:"),
    ("convert this docx to text", Intent.CONVERT, "document:TXT:"),
    ("convert the image I just copied to HEIC", Intent.CLIPBOARD_HEIC, None),
    ("Summarize the text I selected.", Intent.SELECTED_SUMMARY, None),
    ("Fasse die Auswahl zusammen", Intent.SELECTED_SUMMARY, None),
    ("Search for this document.", Intent.SEARCH_FILES, ""),
    ("Find the tax document", Intent.SEARCH_FILES, "tax"),
    ("What is on my calendar today?", Intent.AGENDA, "day"),
    ("Was steht heute in meinem Kalender?", Intent.AGENDA, "day"),
    ("Welche Termine habe ich morgen?", Intent.AGENDA, "day"),
    ("What's up today?", Intent.AGENDA, "day"),
    ("Organize my week", Intent.AGENDA, "week"),
    ("Add dentist tomorrow at 3 pm", Intent.ADD_EVENT, None),
    ("Open calendar", Intent.OPEN_CALENDAR, None),
    ("Keep my Mac awake for two hours.", Intent.DIAGNOSTICS, "keep my mac awake for two hours"),
    ("Halte meinen Mac zwei Stunden wach", Intent.DIAGNOSTICS, "halte meinen mac zwei stunden wach"),
    ("Why is my computer running slowly?", Intent.DIAGNOSTICS, "why is my computer running slowly"),
    ("Organize my Downloads folder.", Intent.MAINTENANCE, "downloads"),
    ("Put VS Code on the left and Brave on the right.", Intent.WINDOW, "put vs code on the left and brave on the right"),
    ("Explain the text on my screen.", Intent.SCREEN, "visual"),
    ("convert 5 km to miles", Intent.CALCULATE, "convert 5 km to miles"),
    ("Search for quarterly report", Intent.UNKNOWN, None),
    ("find large files", Intent.MAINTENANCE, "large"),
])
def test_everyday_requests_route_without_a_model(text, intent, target):
    command = route_command(text)
    assert (command.intent, command.target) == (intent, target)


def test_german_keep_awake_durations():
    assert diagnostic("halte meinen mac für 30 minuten wach") == Request("keep", 1800)
    assert diagnostic("halte meinen mac zwei stunden wach") == Request("keep", 7200)
    assert diagnostic("beende das wachhalten") == Request("stop")


def test_personal_questions_never_plan_a_web_search():
    assert plan_lookup("Was steht heute in meinem Kalender?").need is Need.LOCAL
    assert follow_up("search the web for this", "summarize my calendar for today") is None
    assert follow_up("search the web for this", "password: hunter2hunter2") is None


def test_this_refers_to_the_previous_question():
    plan = follow_up("Search the internet for the latest information about this.", "What is the James Webb telescope?")
    assert plan is not None and plan.need is Need.SEARCH and plan.query == "James Webb telescope" and plan.days == 7
    assert follow_up("search the web for Rust 1.80", "What is Python?") is None


class Backend:
    loaded = True

    def __init__(self):
        self.messages = []

    def stream_chat(self, messages, *, max_tokens, stop_requested=None):
        self.messages = messages
        yield "Answer."


def test_chat_resolves_this_from_history_or_asks_for_a_topic():
    lookup = Mock(side_effect=AssertionError("Nothing to search for"))
    answer = local_chat_reply("search the web for this", [], Backend(), online=True, web_lookup=lookup)
    assert "Tell me what to search for" in answer
    planned = []

    def capture(plan, **_kwargs):
        planned.append(plan)
        return Lookup(plan, (), 1, 1)

    history = [Message(1, "c", "user", "What is the James Webb telescope?", "now")]
    local_chat_reply("look this up online", history, Backend(), online=True, web_lookup=capture)
    assert [plan.query for plan in planned] == ["James Webb telescope"]


def test_convert_command_uses_only_approved_index_matches(monkeypatch, tmp_path):
    from luma.core import controller
    from luma.search.matcher import FileMatch, FileSearch

    found = tmp_path / "holiday.heic"
    match = FileMatch(found, None, 1.0, True)  # type: ignore[arg-type]
    monkeypatch.setattr(controller, "search_files", lambda name, db: FileSearch((match,), match))
    approved = {True}
    monkeypatch.setattr(controller, "can_open_indexed", lambda path, db: approved.pop() if approved else False)
    tools: list[str] = []
    assert controller.process_command("convert holiday.heic to jpeg", on_tool_opened=tools.append).startswith("Opened")
    answer = controller.process_command("convert holiday.heic to jpeg", on_tool_opened=tools.append)
    assert tools == [f"convert:image:JPEG:{found}", "convert:image:JPEG:"]
    assert "no single match in your indexed folders" in answer


def test_command_center_routes_files_by_content_and_explains_skips(app, tmp_path):
    from luma.gui.command_center import CommandCenter

    image = _png(tmp_path)
    pdf = tmp_path / "report.pdf"
    Image.new("RGB", (4, 4)).save(pdf, format="PDF")
    audio = write_wav(tmp_path / "memo.wav")
    junk = tmp_path / "junk.bin"
    junk.write_bytes(bytes(range(256)))
    center = CommandCenter()
    try:
        center.route_files([image, pdf, audio, junk], center.converter)
        assert center.converter.files.count() == 1
        assert center.pdf_converter.source.text() == str(pdf)
        assert center.media.source.text() == str(audio)
        assert center.is_selected(center.converter)
        assert "junk.bin" in center.voice_status.text() and "Choose an image" in center.voice_status.text()
        center.route_files([pdf], center.files)
        assert center.files.selected == pdf and center.is_selected(center.files)
    finally:
        center.close()


def test_spoken_conversion_prepares_the_matching_category(app, tmp_path):
    from luma.gui.command_center import CommandCenter
    from luma.gui.pdf_converter import PdfOperation

    center = CommandCenter()
    try:
        center.open_tool("convert:image:PNG:")
        assert center.is_selected(center.converter) and center.converter.format.currentText() == "PNG"
        assert "PNG is selected" in center.voice_status.text()
        center.open_tool("convert:pdf:JPEG:")
        assert center.pdf_converter.operation.currentData() == PdfOperation.PAGES
        assert "exported as PNG" in center.voice_status.text()
        source = _png(tmp_path)
        center.open_tool(f"convert:image:BMP:{source}")
        assert center.converter.files.count() == 1 and center.converter.format.currentText() == "BMP"
        center.open_tool("files:invoice")
        assert center.is_selected(center.files) and center.files.query.text() == "invoice"
    finally:
        center.close()


def test_image_panel_suggests_a_useful_format_and_remembers_choices(app, tmp_path):
    from PySide6.QtTest import QTest

    from luma.gui.converter import IMAGE_FORMAT_KEY, ImageConverterPanel

    panel = ImageConverterPanel()
    panel.format.setCurrentText("PNG")
    panel.add_files([_png(tmp_path)])
    assert panel.format.currentText() == "JPEG"
    output = tmp_path / "exports"
    panel.folder.setText(str(output))
    panel.format.setCurrentText("BMP")
    panel._convert()
    while panel.busy:
        QTest.qWait(10)
    assert (output / "source-converted.bmp").is_file()
    assert panel.reveal_button.isVisibleTo(panel) and panel.reveal_button.path == output / "source-converted.bmp"
    assert panel.settings.value(IMAGE_FORMAT_KEY) == "BMP"
    again = ImageConverterPanel()
    assert again.format.currentText() == "BMP" and again.folder.text() == str(output)
    assert again.request_format("PNG")
    again.add_files([tmp_path / "source.png"])
    assert again.format.currentText() == "PNG"


def test_media_panel_offers_only_outputs_the_source_can_produce(app, tmp_path):
    from PySide6.QtGui import QStandardItemModel
    from PySide6.QtWidgets import QListView

    from luma.gui.media_converter import MediaConverterPanel

    panel = MediaConverterPanel()
    panel._checked = True
    panel._show_formats(media.FORMATS)
    panel.format.setCurrentIndex(panel.format.findText("MP4 · H.264 + AAC"))
    panel.set_source(write_wav(tmp_path / "memo.wav"))
    model = panel.format.model()
    assert isinstance(model, QStandardItemModel)
    video = [index for index, fmt in enumerate(media.FORMATS) if fmt.video_encoder]
    assert video and not any(model.item(index).isEnabled() for index in video)
    view = panel.format.view()
    assert isinstance(view, QListView) and all(view.isRowHidden(index) for index in video)
    assert not panel.format.currentData().video_encoder
    assert not panel.request_format("MP4")
    assert panel.request_format("FLAC") and panel.format.currentText() == "FLAC"


def test_calendar_today_is_a_whole_day(app):
    from PySide6.QtCore import QTimeZone

    from luma.gui.calendar_panel import _range

    zone = QTimeZone(b"Europe/Zurich")
    start, end = _range(0, zone)
    assert (end - start).total_seconds() in (82_800, 86_400, 90_000) and start.hour == 0
    tomorrow, _ = _range(1, zone)
    assert tomorrow == end


def test_model_proposals_cannot_start_conversions_or_searches():
    from luma.ai.validator import validate_command
    from luma.core.command import Command

    assert not validate_command("convert this image to heic", Command(Intent.CONVERT, "image:HEIC:"))
    assert not validate_command("find the tax document", Command(Intent.SEARCH_FILES, "tax"))
