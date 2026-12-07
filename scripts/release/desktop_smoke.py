"""Exercise the packaged orb and command center with disposable local data."""

import json
import os
import sys
import time
from importlib import import_module
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory


def calendar_creation(window, center) -> dict[str, bool]:
    """Exercise typed and spoken creation and Undo against an isolated provider."""
    from unittest.mock import patch

    import numpy as np
    from PySide6.QtTest import QTest

    from luma.agenda import sources
    from luma.core import controller
    from luma.gui import voice_worker

    def wait_for(condition) -> bool:
        deadline = time.monotonic() + 5
        while not condition() and time.monotonic() < deadline:
            QTest.qWait(25)
        return bool(condition())

    changes: list[tuple[str, str, str]] = []

    def add(draft, stop, *, kind, target, request_id):
        changes.append(("add", draft.title, request_id))
        return sources.Saved("google", "Isolated smoke calendar", request_id)

    def undo(saved, title, stop):
        changes.append(("undo", title, saved.identifier))

    writer = window._agenda_writer()
    target = sources.Target("google", "Isolated smoke calendar")
    with patch.object(controller, "calendar_target", return_value=target), \
         patch.object(writer, "_add", add), patch.object(writer, "_undo", undo):
        center.present()
        center.select(center.chat)
        center.chat.question.setText("Add dentist tomorrow at 15:00")
        center.chat._send()
        typed = wait_for(lambda: len(changes) == 1 and center.status_action.isVisible() and not center.chat.busy)
        typed = typed and changes[0][:2] == ("add", "Dentist") and center.status_action.text() == "Undo"
        center.status_action.click()
        removed = wait_for(lambda: len(changes) == 2 and not writer.busy)
        removed = removed and changes[1] == ("undo", "Dentist", changes[0][2])
        with patch.object(voice_worker, "record_audio", return_value=np.zeros(32, dtype=np.float32)), \
             patch.object(voice_worker, "transcribe_audio", return_value="Trag morgen um 15 Uhr einen Zahnarzttermin ein"):
            window.manager._start(voice_worker.VoiceWorker())
            spoken = wait_for(lambda: len(changes) == 3 and center.status_action.text() == "Rückgängig"
                              and window.manager.voice_worker is None)
        spoken = spoken and changes[2][:2] == ("add", "Zahnarzttermin")
        center.status_action.click()
        voice_undo = wait_for(lambda: len(changes) == 4 and not writer.busy)
        voice_undo = voice_undo and changes[3] == ("undo", "Zahnarzttermin", changes[2][2])
    return {"calendar_created_from_typed_input": typed, "calendar_typed_undo": removed,
            "calendar_created_from_spoken_input": spoken, "calendar_spoken_undo": voice_undo}


def desktop_smoke(output: str) -> None:
    from datetime import datetime, timedelta
    from unittest.mock import patch
    from zoneinfo import ZoneInfo

    from PIL import Image, ImageDraw, ImageFont
    from PySide6.QtCore import QPoint, QSettings, Qt, QTimer, QUrl
    from PySide6.QtGui import QColor, QFontInfo, QImage, QPainter, QPalette
    from PySide6.QtMultimedia import QMediaDevices, QSoundEffect
    from PySide6.QtWidgets import QApplication, QLabel, QMessageBox, QSlider, QWidget
    from smoke_pdf import SAMPLE_PAGES, write_searchable_pdf

    from luma import paths
    from luma.automations import AutomationStore, Step
    from luma.clipboard import Item, text_item
    from luma.clipboard.store import ClipboardStore
    from luma.converter.executables import installed_executable
    from luma.converter.heif import read_heif
    from luma.converter.images import convert_image
    from luma.core.command import Intent
    from luma.documents import read_document
    from luma.gui import clipboard_history, selected_text
    from luma.gui import window as desktop
    from luma.gui.display_options import DisplayOptions
    from luma.gui.feedback import Cue
    from luma.gui.model_setup import ModelSetupDialog
    from luma.gui.pdf_converter import PdfOperation
    from luma.gui.typography import install_typography
    from luma.maintenance.plans import inspect
    from luma.maintenance.scope import Scope
    from luma.memory.conversations import ConversationStore
    from luma.search.catalog import save_folders
    from luma.selection import Capture, Source, Status
    from luma.window_management import adapter

    app = QApplication([])
    geist_available = install_typography(app) and QFontInfo(app.font()).family() == "Geist"
    app.setApplicationName(paths.APPLICATION_NAME)
    native_hardware = app.platformName() == "cocoa" and os.environ.get("LUMA_SMOKE_HARDWARE") == "1"
    existing_models = paths.data_directory() / "models" if native_hardware else None
    island_requests = app.platformName() == "cocoa" and os.environ.get("LUMA_SMOKE_ISLAND_REQUESTS") in {"1", "files"}
    island_models = paths.data_directory() / "models" if island_requests else None
    with TemporaryDirectory(prefix="luma-desktop-smoke-") as temporary:
        root = Path(temporary)
        paths.QStandardPaths.writableLocation = lambda _location: str(root)
        QSettings.setDefaultFormat(QSettings.Format.IniFormat)
        QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(root))
        QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.SystemScope, str(root / "system"))
        settings = paths.application_settings()
        settings.setValue("feedback/sounds", False)
        settings.sync()
        save_folders(paths.database_path(), [], mode="off")
        if island_models is not None and island_models.is_dir():
            (paths.data_directory() / "models").symlink_to(island_models, target_is_directory=True)

        window = desktop.LumaWindow()
        window.show()
        window._show_command_center()
        center = window._command_center
        if center is None or not center.isVisible():
            raise RuntimeError("Could not open the packaged command center")
        if island_requests and os.environ.get("LUMA_SMOKE_ISLAND_ONLY") == "1":
            from island_requests_smoke import island_only

            island_only(output, window, center)
            return

        def capture(name: str, background: tuple[str] | tuple[str, str] = ("#d4dce8",)) -> bool | None:
            target = os.environ.get("LUMA_SMOKE_SCREENSHOTS")
            if not target:
                return None
            folder = Path(target)
            folder.mkdir(parents=True, exist_ok=True)
            app.processEvents()
            visible_panel = window.reply if window.reply.isVisible() else center
            bounds = window.frameGeometry().united(visible_panel.frameGeometry()).adjusted(-12, -12, 12, 12)
            canvas = QImage(bounds.size(), QImage.Format.Format_RGB32)
            canvas.fill(QColor(background[0]))
            if len(background) > 1:
                fill = QPainter(canvas)
                fill.fillRect(canvas.width() // 2, 0, canvas.width(), canvas.height(), QColor(background[1]))
                fill.end()
            fixture = canvas.copy()
            painter = QPainter(canvas)
            try:
                painter.drawPixmap(window.mapToGlobal(QPoint()) - bounds.topLeft(), window.grab())
                painter.drawPixmap(visible_panel.mapToGlobal(QPoint()) - bounds.topLeft(), visible_panel.grab())
            finally:
                painter.end()
            if not canvas.save(str(folder / f"{name}.png")):
                raise RuntimeError("Could not save the desktop screenshot")
            if name.startswith("orb-") and app.platformName() == "cocoa":
                from PySide6.QtGui import QPixmap

                screen = window.screen()
                if not screen.geometry().contains(bounds):
                    return None
                backdrop = QLabel(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint)
                backdrop.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
                backdrop.setPixmap(QPixmap.fromImage(fixture))
                backdrop.setGeometry(bounds)
                try:
                    backdrop.show()
                    backdrop.raise_()
                    window.raise_()
                    window.reply.raise_()
                    app.processEvents()
                    time.sleep(0.12)
                    origin = bounds.topLeft() - screen.geometry().topLeft()
                    screenshot = screen.grabWindow(0, origin.x(), origin.y(), bounds.width(), bounds.height())
                    image = screenshot.toImage()
                    if not image.isNull() and image.pixelColor(2, 2) == QColor(background[0]) and image.pixelColor(
                        image.width() - 3, image.height() - 3,
                    ) == QColor(background[-1]) and image.pixelColor(image.width() // 2, image.height() // 4) != QColor(
                        background[-1],
                    ):
                        screenshot.save(str(folder / f"{name}-native.png"))
                finally:
                    backdrop.close()
            if visible_panel is not center or app.platformName() != "windows" or os.environ.get("GITHUB_ACTIONS") != "true":
                return None
            screen = center.screen()
            if screen is None or not screen.geometry().contains(bounds):
                return None
            backdrop = QWidget(
                None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowDoesNotAcceptFocus,
            )
            backdrop.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
            backdrop.setAutoFillBackground(True)
            backdrop.setGeometry(bounds)
            origin = bounds.topLeft() - screen.geometry().topLeft()
            sample = center.mapToGlobal(QPoint(9, 70)) - bounds.topLeft()
            samples = []
            colors = ("#29517a", "#f5ae81") if name == "01-assistant" else ("#29517a",)
            try:
                for index, color in enumerate(colors):
                    fill = QColor(color)
                    palette = backdrop.palette()
                    palette.setColor(QPalette.ColorRole.Window, fill)
                    backdrop.setPalette(palette)
                    backdrop.show()
                    backdrop.raise_()
                    window.raise_()
                    center.raise_()
                    app.processEvents()
                    time.sleep(0.15)
                    desktop = screen.grabWindow(0, origin.x(), origin.y(), bounds.width(), bounds.height())
                    if desktop.isNull():
                        return None
                    image = desktop.toImage()
                    # Both corners should belong to the fixture before we save a desktop capture.
                    if image.pixelColor(2, 2) != fill or image.pixelColor(image.width() - 3, image.height() - 3) != fill:
                        return None
                    ratio = desktop.devicePixelRatio()
                    samples.append(image.pixelColor(round(sample.x() * ratio), round(sample.y() * ratio)))
                    suffix = "-warm" if index else ""
                    desktop.save(str(folder / f"{name}-composited{suffix}.png"))
                if len(samples) == 2:
                    return any(abs(a - b) > 5 for a, b in zip(samples[0].getRgb(), samples[1].getRgb()))
            finally:
                backdrop.close()
            return None

        material_backend = center.material_backend
        model_setup = ModelSetupDialog(window)
        model_setup.show()
        app.processEvents()
        model_material = model_setup.material_backend
        model_setup.close()
        center.present()

        def controls_fit(*widgets: QWidget) -> bool:
            app.processEvents()
            return all(
                widget.height() >= widget.fontMetrics().height() + 8
                and widget.visibleRegion().boundingRect().size() == widget.size()
                for widget in widgets
            )

        tone = paths.resource_path("assets", "sounds", f"{Cue.RESPONSE.value}.wav")
        audio_output = not QMediaDevices.defaultAudioOutput().isNull()
        audio_preview = None
        if audio_output:
            player = QSoundEffect(app)
            player.setVolume(0)
            player.setSource(QUrl.fromLocalFile(str(tone)))
            audio_deadline = time.monotonic() + 2
            while player.status() == QSoundEffect.Status.Loading and time.monotonic() < audio_deadline:
                app.processEvents()
                time.sleep(0.01)
            if player.status() == QSoundEffect.Status.Ready:
                player.play()
                app.processEvents()
            audio_preview = player.isPlaying()
            player.stop()
            player.setSource(QUrl())
            player.deleteLater()
        feedback_available = (
            tone.read_bytes().startswith(b"RIFF")
            and any(slider.accessibleName() == "Interaction sound volume" for slider in center.findChildren(QSlider))
            and (not audio_output or audio_preview is True)
        )
        center.theme.setCurrentText("Light")
        windows_backdrop_reacts = capture("01-assistant")
        empty_assistant = center.chat.splitter.isHidden()
        assistant_controls_fit = controls_fit(center.chat.history_button, center.chat.talk_button, center.chat.question)
        center.theme.setCurrentText("Dark")
        capture("04-dark-assistant")
        center.theme.setCurrentText("Light")
        center.select(center.calendar)
        capture("05-calendar-connection")
        calendar_controls_fit = controls_fit(center.calendar.connect_button)
        center.select(center.chat)
        # A live-data question exercises the offline chat path and SQLite
        # without installing a model or making a network request.
        initial_online_lookup = center.chat.online_lookup.isChecked()
        center.chat.online_lookup.setChecked(False)
        center.chat.question.setText("What is the current population?")
        center.chat.send_button.click()
        center.show_converter()
        capture("06-empty-converter")
        source = root / "sample.png"
        Image.new("RGB", (64, 48), "blue").save(source)
        original = source.read_bytes()
        center.converter.add_files([source])
        capture("02-converter")
        converter_controls_fit = controls_fit(center.converter.convert_button)
        center.converter.format.setCurrentText("PNG")
        center.converter.folder.setText(str(root / "exports"))
        center.converter.convert_button.click()

        pdf = root / "sample.pdf"
        write_searchable_pdf(pdf)
        center.pdf_converter.source.setText(str(pdf))
        center.pdf_converter.folder.setText(str(root / "exports"))
        center.pdf_converter.dpi.setValue(72)
        center.pdf_converter.export.click()
        center.files.selected = pdf
        center.files._act("read")

        schedules = AutomationStore(window.automations.path)
        now = int(time.time())
        workflow = schedules.approve(
            "Smoke calculation", (Step(Intent.CALCULATE, "8 + 4"),), now, 0, now + 600, approved=True,
        )
        window.automations.run(workflow)

        def wait_for_jobs() -> None:
            deadline = time.monotonic() + 15
            while (center.busy or window._desktop_worker is not None) and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(0.01)

        wait_for_jobs()

        conversation_id = center.chat.active_id
        messages = center.chat.store.messages(conversation_id) if conversation_id is not None else []
        chat_detail = {
            "initial_online_lookup": initial_online_lookup,
            "stored_roles": [message.role for message in messages],
            "transcript": center.chat.transcript.toPlainText(),
            "completed": not center.chat.busy,
        }
        center.chat.new_button.click()
        center.chat.question.setText("Solve 2x + 5 = 17")
        center.chat.send_button.click()
        wait_for_jobs()
        calculation_id = center.chat.active_id
        calculated = center.chat.store.messages(calculation_id) if calculation_id is not None else []
        archive = root / "history.jsonl"
        with archive.open("wb") as backup:
            archived_count = center.chat.store.write_archive(backup.write)
        restored = ConversationStore(root / "restored.sqlite3")
        restored_count, skipped = restored.restore_archive(archive)
        converted = root / "exports" / "sample-converted.png"
        image_ok = False
        if converted.is_file():
            with Image.open(converted) as image:
                image_ok = image.size == (64, 48) and image.format == "PNG"
        exported_page = root / "exports" / "sample-pages" / "page-001.png"
        pdf_ok = False
        if exported_page.is_file():
            with Image.open(exported_page) as image:
                pdf_ok = image.width > 0 and image.height > 0 and image.format == "PNG"

        center.converter.format.setCurrentText("PDF")
        center.converter.convert_button.click()
        wait_for_jobs()
        combined = root / "exports" / "images-converted.pdf"
        combined_ok = False
        if combined.is_file():
            with combined.open("rb") as document:
                combined_ok = document.read(5) == b"%PDF-"
        pdf_tools: dict[str, bool] = {}
        if installed_executable("qpdf") is not None:
            searchable = root / "searchable.pdf"
            write_searchable_pdf(searchable, tuple(f"Searchable page {number}" for number in range(1, 41)))
            center.pdf_converter.source.setText(str(searchable))
            center.pdf_converter.operation.setCurrentIndex(center.pdf_converter.operation.findData(PdfOperation.OPTIMIZE))
            center.pdf_converter.export.click()
            wait_for_jobs()
            optimized = root / "exports" / "searchable-converted.pdf"
            pdf_tools["qpdf"] = (
                optimized.is_file() and optimized.stat().st_size < searchable.stat().st_size
                and read_document(optimized) == read_document(searchable)
            )
        if combined_ok and installed_executable("pdfimages") is not None:
            center.pdf_converter.source.setText(str(combined))
            center.pdf_converter.operation.setCurrentIndex(center.pdf_converter.operation.findData(PdfOperation.IMAGES))
            center.pdf_converter.export.click()
            wait_for_jobs()
            embedded = root / "exports" / "images-converted-images"
            pdf_tools["pdfimages"] = len(list(embedded.glob("*.png"))) == 1
        heif_formats = tuple(name for name in ("HEIC", "HEIF") if center.converter.format.findText(name) >= 0)
        heif_roundtrips = []
        for name in heif_formats:
            center.converter.format.setCurrentText(name)
            center.converter.convert_button.click()
            wait_for_jobs()
            encoded = root / "exports" / f"sample-converted.{name.lower()}"
            if not encoded.is_file():
                continue
            decoded = convert_image(encoded, root / "exports", "PNG")
            with Image.open(decoded.output) as image:
                if image.size == (64, 48) and encoded.read_bytes()[4:8] == b"ftyp":
                    heif_roundtrips.append(name)
        center.close()
        window._on_result_ready("Result: 26750")
        capture("03-response")
        compact = (
            380 <= center.width() <= 460 and not center.isVisible()
            and window.reply.isVisible() and window.reply.text.text() == "26,750"
            and window.reply.frameGeometry().top() > window.orb.mapToGlobal(window.orb.rect().bottomLeft()).y()
        )
        window._dismiss_response()
        if os.environ.get("LUMA_SMOKE_ORB_BACKDROPS") == "1":
            from luma.core.controller import process_command

            scenarios = {
                "40": process_command("20 + 20"), "600": process_command("300 + 300"),
                "negative": process_command("20 - 270"), "decimal": process_command("25 / 8"),
                "large": process_command("1250000 + 5000000"), "ordinary": "Opened Converter.",
                "weather": "Zurich · Tomorrow\nCloudy, 4 to 8 °C\n30% chance of rain · wind up to 12 km/h",
            }
            for label, background in (("bright", ("#f5f7fb",)), ("dark", ("#181e2a",)),
                                      ("mixed", ("#eef1f7", "#222938"))):
                for kind, message in scenarios.items():
                    window._on_result_ready(message)
                    capture(f"orb-{label}-{kind}", background)
            window._dismiss_response()
        paragraph = (
            "A lunar eclipse happens when Earth passes between the Sun and the Moon. "
            "A reddish colour is possible during a total eclipse because the atmosphere scatters shorter wavelengths. "
            "In a partial eclipse, only some of the Moon crosses the darkest shadow. "
            "The event is visible from locations where the Moon is above the horizon at the time."
        )
        # A paragraph is shown completely beneath the orb; only longer answers continue in Details.
        window._on_result_ready(paragraph)
        full_paragraph = window.reply.text.text() == paragraph and not window.reply.details.isVisible()
        window._dismiss_response()
        window._on_result_ready(" ".join([paragraph] * 4))
        capture("07-long-orb-response")
        long_response = full_paragraph and window.reply.details.isVisible() and not center.isVisible()
        window._dismiss_response()
        window._show_command_center()
        display = center._display_options
        center._display_options = DisplayOptions(reduce_transparency=True)
        center._apply_theme()
        reduced_transparency = center.material_backend == "Qt opaque"
        center._display_options = DisplayOptions(high_contrast=True)
        center._apply_theme()
        high_contrast = center.material_backend == "Qt opaque"
        center._display_options = display
        center._apply_theme()
        center.close()
        closed = not center.isVisible() and not center.surface.native
        window._show_command_center()
        reopened = center.isVisible() and center.material_backend == material_backend
        selection_surface = (
            center.pages.isVisible() and center.navigation.count() == 4 and center.material_backend == material_backend
            and all(action.text() != "Selected Text…" for action in window.context_menu.menu.actions())
        )
        if sys.platform == "win32":
            from luma.selection.windows import create_automation

            automation, uia = create_automation()
            selection_native = bool(automation) and uia.UIA_IsPasswordPropertyId == 30019 and uia.UIA_TextPatternId == 10014
            del automation
        elif sys.platform == "darwin":
            from luma.selection.macos import MacSelection

            ax = MacSelection().ax
            value = ax.AXValueCreate(ax.kAXValueCFRangeType, (0, 5))
            selection_native = ax.AXValueGetValue(value, ax.kAXValueCFRangeType, None) == (True, (0, 5))
        else:
            selection_native = True
        if sys.platform in ("darwin", "win32"):
            from luma.selection.shortcut import register

            binding = register("J", lambda: None)
            try:
                command_binding = register("L", lambda: None, purpose="panel")
                command_binding.close()
            finally:
                binding.close()
        summary_source = Source("synthetic.editor", "Test Editor", 1)
        settings.setValue(selected_text.APPROVALS_KEY, [summary_source.identifier])
        captured = Capture(Status.OK, "Disposable selected paragraph", summary_source)
        with patch.object(selected_text, "capture_selection", return_value=captured) as capture, patch.object(
            selected_text, "answer_selection", return_value="Disposable on-device summary.",
        ):
            window.manager.tool_requested.emit("selected-summary")
            app.processEvents()
            deadline = time.monotonic() + 10
            while (window._selection_worker is not None or window._selection_answer is not None) and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(0.01)
            wait_for_jobs()
        summarized = (
            center.chat.orb_result.toPlainText() == "Disposable on-device summary."
            and capture.call_args is not None and capture.call_args.args[0] == {summary_source.identifier}
        )
        center.chat.clear_orb_result()
        center.open_tool("clipboard-search:")
        history = center.clipboard_history
        clipboard_surface = (
            history is not None and history.isVisible() and not history.enabled and history.paused
            and history.store is None and center.navigation.count() == 4 and center.material_backend == material_backend
        )
        center.dismiss_clipboard_history()
        fixture = text_item("Synthetic clipboard fixture")
        history_path = root / "clipboard-smoke.sqlite3"
        history_key = b"s" * 32
        ClipboardStore(history_path, history_key).save(fixture, 7)
        history_db = ClipboardStore(history_path, history_key)
        seals = history_db.search("clipboard fixture", 7)
        clipboard_encrypted = (
            len(seals) == 1 and history_db.fetch(seals[0].id, 7) == fixture
            and fixture.data not in history_path.read_bytes()
        )
        history_db.clear()
        clipboard_encrypted = clipboard_encrypted and not history_db.search("", 7)
        clipboard_native = True
        platform = sys.platform
        if platform == "darwin":
            from luma.clipboard.macos import _secure_input, read_macos

            kit = import_module("AppKit")
            board = kit.NSPasteboard.pasteboardWithUniqueName()
            try:
                board.clearContents()
                text = fixture.data.decode()
                wrote = board.setString_forType_(text, kit.NSPasteboardTypeString)
                clipboard_native = (
                    callable(_secure_input()) and bool(wrote)
                    and read_macos((), image_only=False, explicit=True, board=board) == fixture
                    and board.stringForType_(kit.NSPasteboardTypeString) == text
                )
            finally:
                board.releaseGlobally()
        elif platform == "win32":
            from luma.clipboard.windows import Listener, _Clipboard

            native_listener = Listener(int(center.winId()), lambda: None, lambda: None)
            try:
                clipboard_native = isinstance(_Clipboard().sequence(), int)
            finally:
                native_listener.close()
        center.converter.files.clear()
        clipboard_exports = root / "clipboard-exports"
        center.converter.folder.setText(str(clipboard_exports))
        encoded = BytesIO()
        Image.new("RGB", (32, 24), "#29517a").save(encoded, format="PNG")
        image_fixture = Item("image", encoded.getvalue())
        reads: list[bool] = []

        def fixture_reader(_exclusions, *, image_only, explicit, recording_apps) -> Item:
            reads.append(image_only and not explicit and not recording_apps)
            return image_fixture

        original_reader = clipboard_history.read_current
        clipboard_history.read_current = fixture_reader
        try:
            center.select(center.chat)
            center.chat.question.setText("Convert the image I just copied to HEIC.")
            center.chat.send_button.click()
            wait_for_jobs()
        finally:
            clipboard_history.read_current = original_reader
        if "HEIC" in heif_formats:
            clipboard_heic = (
                reads == [True] and center.converter.format.currentText() == "HEIC"
                and center.converter.files.count() == 1 and not clipboard_exports.exists()
            )
            center.converter.convert_button.click()
            wait_for_jobs()
            outputs = list(clipboard_exports.glob("*.heic"))
            clipboard_heic = clipboard_heic and len(outputs) == 1
            if outputs:
                details = center.converter.log.toPlainText()
                clipboard_heic = (clipboard_heic and str(outputs[0]) in details
                                  and f"{outputs[0].stat().st_size:,} bytes" in details)
                with read_heif(outputs[0]) as converted_clipboard:
                    clipboard_heic = clipboard_heic and converted_clipboard.size == (32, 24)
        else:
            clipboard_heic = (
                not reads and center.converter.files.count() == 0 and not clipboard_exports.exists()
                and "encoder is unavailable" in center.voice_status.text()
            )
        center.select(center.chat)
        center.chat.question.setText("Extract the text from this screenshot.")
        center.chat.send_button.click()
        screen_panel = center.screen_panel
        if screen_panel is None:
            raise RuntimeError("The screen OCR command did not open the compact panel.")
        screen_surface = (
            screen_panel.isVisible() and screen_panel._image is None and not screen_panel.busy
            and center.navigation.count() == 4 and center.material_backend == material_backend
        )
        frame = Image.new("RGB", (1550, 450), "white")
        draw = ImageDraw.Draw(frame)
        font = ImageFont.truetype(str(paths.resource_path("assets", "geist", "Geist-Regular.ttf")), 54)
        english, german = "Project status: The quick brown fox.", "Überprüfung abgeschlossen. Grüße aus Zürich."
        draw.text((64, 60), english, fill="black", font=font)
        draw.text((64, 214), german, fill="black", font=font)
        screen_panel._adopt(frame)
        screen_panel.extract.click()
        wait_for_jobs()
        extracted = screen_panel.output.toPlainText()
        screen_ocr = (
            english in extracted and german in extracted
            and screen_panel._image is None and screen_panel.preview.pixmap.isNull()
        )
        screen_ocr_detail = {
            "fixture_text": extracted, "status": screen_panel.status.text(),
            "mode": screen_panel.mode, "language": screen_panel.language.currentData(),
            "image_released": screen_panel._image is None and screen_panel.preview.pixmap.isNull(),
        }
        center.dismiss_screen()
        screen_surface = screen_surface and center.pages.isVisible() and not screen_panel.output.toPlainText()
        screen_native = False
        if platform == "darwin":
            kit = import_module("ScreenCaptureKit")
            from luma.screen.macos import _observer_class

            screen_native = bool(_observer_class()) and callable(
                kit.SCScreenshotManager.captureImageWithFilter_configuration_completionHandler_,
            )
        elif platform == "win32":
            from luma.screen.windows import capture_library

            capture_dll, _ = capture_library()
            screen_native = callable(capture_dll.luma_capture_start)
        source_heif = os.environ.get("LUMA_SMOKE_SOURCE_HEIF")
        if source_heif is None:
            heif_availability_matches = sys.platform != "darwin" or "HEIC" in heif_formats
        else:
            heif_availability_matches = ",".join(heif_formats) == source_heif
        displays = adapter().displays() if platform in {"darwin", "win32"} else ()
        window_coordinates = bool(displays) and all(
            display.work.width > 0 and display.work.height > 0 and display.bounds.contains(display.work)
            for display in displays
        )
        center.select(center.chat)
        center.chat.question.setText("Focus synthetic unsupported application.")
        center.chat.send_button.click()
        wait_for_jobs()
        window_command = "Name a supported application" in center.voice_status.text() and center.navigation.count() == 4
        center.chat.question.setText("How much free storage do I have?")
        center.chat.send_button.click()
        wait_for_jobs()
        diagnostic = "GiB free" in center.chat.orb_result.toPlainText() and not window.keep_awake_label.isVisible()
        synthetic_home = root.resolve() / "maintenance-smoke"
        synthetic_downloads = synthetic_home / "Downloads"
        synthetic_downloads.mkdir(parents=True)
        note = synthetic_downloads / "example.txt"
        note.write_text("Disposable maintenance fixture", encoding="utf-8")
        old = time.time() - 120
        os.utime(note, (old, old))
        center.chat.question.setText("Clean up my Downloads folder.")
        center.chat.send_button.click()
        app.processEvents()
        panel = center.maintenance
        maintenance = panel is not None and panel.isVisible() and center.navigation.count() == 4
        if panel is not None and maintenance:
            scope = Scope.grant(synthetic_downloads, home=synthetic_home)
            panel._show_snapshot(inspect(scope, "downloads", lambda: False))
            item = panel.listing.item(0)
            assert item is not None
            maintenance = item.checkState() == Qt.CheckState.Unchecked and not panel.review.isEnabled()
            item.setCheckState(Qt.CheckState.Checked)
            panel.review.click()
            wait_for_jobs()
            maintenance = maintenance and panel.plan is not None and note.exists() and not panel._journal().path.exists()
            with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
                panel.apply.click()
            maintenance = maintenance and note.exists()
            with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
                panel.apply.click()
            wait_for_jobs()
            moved = synthetic_downloads / "Documents" / note.name
            maintenance = maintenance and not note.exists() and moved.is_file() and "1 verified move" in panel.status.text()
            panel.undo.click()
            wait_for_jobs()
            with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
                panel.apply.click()
            wait_for_jobs()
            maintenance = (maintenance and not moved.exists() and note.is_file()
                           and note.read_text(encoding="utf-8") == "Disposable maintenance fixture")
        center.select(center.chat)
        settings.setValue("awake/battery", 10)
        center.chat.question.setText("Keep the computer awake for one minute.")
        center.chat.send_button.click()
        app.processEvents()
        awake = window._power
        power_started = awake is not None and awake.deadline is not None and window.keep_awake_label.isVisible()
        center.chat.question.setText("Stop keeping my computer awake.")
        center.chat.send_button.click()
        app.processEvents()
        power_stopped = awake is not None and awake.deadline is None and not window.keep_awake_label.isVisible()
        if power_started and power_stopped:
            center.chat.question.setText("Keep the computer awake for one minute.")
            center.chat.send_button.click()
            app.processEvents()
        # Everyday requests reach the same validated tools from typed text.
        center.chat.question.setText("Convert this image to PNG.")
        center.chat.send_button.click()
        unknown = root / "unknown.bin"
        unknown.write_bytes(bytes(range(256)))
        center.route_files([unknown], center.converter)
        everyday = (
            center.is_selected(center.converter) and center.converter.format.currentText() == "PNG"
            and "Choose an image" in center.voice_status.text()
        )
        # A calendar question without a connection offers the ways to connect; the smoke declines.
        from luma.gui.calendar_panel import ConnectDialog

        offered: list[str] = []

        def decline_chooser() -> None:
            dialog = QApplication.activeModalWidget()
            if isinstance(dialog, ConnectDialog):
                offered.append(dialog.windowTitle())
                dialog.reject()

        chooser = QTimer()
        chooser.timeout.connect(decline_chooser)
        chooser.start(50)
        center.chat.question.setText("What is on my calendar today?")
        center.chat.send_button.click()
        deadline = time.monotonic() + 15
        while not offered and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.02)
        chooser.stop()
        calendar_offered = len(offered) == 1 and center.is_selected(center.calendar) and not center.calendar.connected
        everyday = everyday and calendar_offered
        center.show_status("")
        if platform == "darwin":
            from notch_smoke import macos_notch_smoke

            notch_checks = macos_notch_smoke(window, center)
        else:
            from luma.gui.status_pill import PILL_ENABLED

            initially_shown = window._notch is not None
            center._save_overlay_option(PILL_ENABLED, False)
            released = window._notch is None
            center._save_overlay_option(PILL_ENABLED, True)
            notch_checks = {
                "status_overlay_optional": initially_shown and released and center.navigation.count() == 4,
            }
            if app.platformName() == "windows":
                import asyncio

                from luma.gui.windows_overlay import WindowsOverlay
                from luma.playback.windows import WindowsMedia

                async def native_media_available():
                    media = WindowsMedia(lambda: None)
                    try:
                        return isinstance(await media.read(), tuple)
                    finally:
                        media.close()

                notch_checks["windows_native_media_api"] = asyncio.run(native_media_available())

                overlay = window._notch.renderer if window._notch is not None else None
                notch_checks["windows_overlay_passive"] = bool(
                    isinstance(overlay, WindowsOverlay)
                    and overlay.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus
                    and overlay.windowFlags() & Qt.WindowType.WindowTransparentForInput
                )
        hardware = None
        if existing_models is not None:
            from hardware_smoke import exercise

            hardware = exercise(window, root, existing_models)
        results = {
            **notch_checks,
            "geist_font_available": geist_available,
            "offline_preferences_isolated": not initial_online_lookup
            and Path(center.chat.settings.fileName()).is_relative_to(root),
            "conversation_roundtrip": [message.role for message in messages] == ["user", "assistant"]
            and "cannot verify" in messages[-1].content,
            "conversation_archive": archived_count == restored_count == 2 and not skipped
            and calculation_id is not None and restored.messages(calculation_id)[-1].content == "x = 6",
            "conversion": image_ok and source.read_bytes() == original,
            "pdf_export": pdf_ok,
            "installed_pdf_tools": all(pdf_tools.values()),
            "image_to_pdf": combined_ok,
            "pdf_text": "\n\n".join(SAMPLE_PAGES) in center.files.preview.toPlainText(),
            "scheduled_calculation": any(
                run.status == "completed" and "8 + 4 = 12" in run.detail for run in schedules.history(workflow)
            ),
            "on_device_chat_only": not hasattr(center.chat, "reply_source") and "Integrations" not in [
                center.settings_group.navigation.itemText(index) for index in range(center.settings_group.navigation.count())
            ],
            "calendar_disconnected_by_default": not center.calendar.connected,
            "calendar_question_offers_to_connect": calendar_offered,
            "calendar_time_zone_data": (
                datetime(2026, 1, 1, tzinfo=ZoneInfo("Europe/Zurich")).utcoffset() == timedelta(hours=1)
                and datetime(2026, 7, 1, tzinfo=ZoneInfo("Europe/Zurich")).utcoffset() == timedelta(hours=2)
            ),
            "local_calculation": len(calculated) == 2 and calculated[-1].content == "x = 6",
            "interaction_feedback": feedback_available,
            "heif_codec_checked": tuple(heif_roundtrips) == heif_formats and heif_availability_matches,
            "compact_orb_panel": compact and closed and reopened and empty_assistant and long_response,
            "compact_controls_fit": assistant_controls_fit and calendar_controls_fit and converter_controls_fit,
            "accessible_material_switching": reduced_transparency and high_contrast,
            "selected_text_surface": selection_surface,
            "selected_text_voice_summary": summarized,
            "selected_text_native_binding": selection_native,
            "clipboard_surface": clipboard_surface,
            "clipboard_encrypted_store": clipboard_encrypted,
            "clipboard_native_binding": clipboard_native,
            "clipboard_heic_command": clipboard_heic,
            "screen_compact_surface": screen_surface,
            "screen_bilingual_local_ocr": screen_ocr,
            "screen_native_capture_binding": screen_native,
            "window_monitor_coordinates": window_coordinates,
            "window_command_dispatch": window_command,
            "on_demand_diagnostics": diagnostic,
            "maintenance_preview_approve_undo": maintenance,
            "native_keep_awake_start_and_stop": power_started and power_stopped,
            "everyday_commands_and_file_routing": everyday,
            "expected_native_material": sys.platform != "darwin"
            or center._display_options.high_contrast or center._display_options.reduce_transparency
            or material_backend == "NSGlassEffectView",
            "model_setup_material": sys.platform != "darwin"
            or center._display_options.high_contrast or center._display_options.reduce_transparency
            or model_material == "NSGlassEffectView",
        }
        results.update(calendar_creation(window, center))
        QTimer.singleShot(0, window._quit_luma)
        QTimer.singleShot(10000, lambda: app.exit(2))
        code = app.exec()
        results["shutdown"] = code == 0 and window._shutdown_complete and not center.busy
        results["keep_awake_released_on_shutdown"] = awake is not None and awake.deadline is None
        results["notch_released_on_shutdown"] = window._notch is None

        diagnostics = {
            **results, "native_glass": material_backend == "NSGlassEffectView",
            "material_backend": material_backend,
            "windows_backdrop_reacts_to_background": windows_backdrop_reacts,
            "heif_formats": heif_formats, "heif_roundtrips": heif_roundtrips, "source_heif_formats": source_heif,
            "pdf_tools_exercised": pdf_tools, "audio_output_available": audio_output,
            "audio_preview_playback": audio_preview,
        }
        if app.platformName() == "cocoa" and getattr(sys, "frozen", False):
            from luma.audio.macos_permissions import MacOSMicrophonePermission

            quartz = import_module("Quartz")
            services = import_module("ApplicationServices")
            diagnostics["installed_permissions"] = {
                "microphone": MacOSMicrophonePermission().status().name,
                "screen_recording": bool(quartz.CGPreflightScreenCaptureAccess()),
                "accessibility": bool(services.AXIsProcessTrusted()),
            }
        if hardware is not None:
            diagnostics["hardware"] = hardware
        if not results["conversation_roundtrip"]:
            diagnostics["chat_detail"] = chat_detail
        if not screen_ocr:
            diagnostics["ocr_fixture_detail"] = screen_ocr_detail
        Path(output).write_text(json.dumps(diagnostics, indent=2), encoding="utf-8")
        if not all(results.values()):
            raise SystemExit(1)
