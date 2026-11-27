from io import BytesIO
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMainWindow, QMessageBox

from luma.clipboard import ClipboardError, Item, text_item, verify_item
from luma.clipboard import macos as mac
from luma.clipboard import store as storage
from luma.clipboard import windows as win
from luma.converter.heif import heif_encoder, read_heif
from luma.converter.images import ClipboardImage, ConversionError, convert_image
from luma.core.command import Intent
from luma.core.controller import process_command
from luma.gui import clipboard_history
from luma.gui.command_center import CommandCenter
from luma.nlu.router import route_command
from luma.paths import application_settings

KEY = bytes(range(32))


def sample_image() -> Item:
    with BytesIO() as stream:
        Image.new("RGBA", (20, 16), (30, 70, 90, 130)).save(stream, format="PNG")
        return Item("image", stream.getvalue())


def test_persisted_history_is_encrypted_and_searchable_after_restart(tmp_path):
    path = tmp_path / "history.sqlite3"
    store = storage.ClipboardStore(path, KEY)
    item = text_item("  Sehr vertraulich — Beispiel\n")
    store.save(item, 7)
    assert item.data not in path.read_bytes()
    restarted = storage.ClipboardStore(path, KEY)
    entry, = restarted.search("VERTRAULICH", 7)
    assert restarted.fetch(entry.id, 7) == item
    assert len(restarted.search("", 7)) == 1
    with pytest.raises(ClipboardError, match="authenticated"):
        storage.ClipboardStore(path, b"x" * 32).search("", 7)


def test_duplicate_moves_to_front_without_renewing_expiration_and_clock_rollback(tmp_path):
    now = [2 * storage.DAY]
    store = storage.ClipboardStore(tmp_path / "history.sqlite3", KEY, now=lambda: now[0])
    store.save(text_item("Alpha"), 1)
    now[0] += 10
    store.save(text_item("Beta"), 1)
    store.save(text_item("Alpha"), 1)
    assert [item.preview for item in store.search("", 1)] == ["Alpha", "Beta"]
    now[0] += storage.DAY - 10
    assert [item.preview for item in store.search("", 1)] == ["Beta"]
    now[0] -= storage.DAY
    assert [item.preview for item in store.search("", 1)] == ["Beta"]


def test_count_quota_byte_quota_delete_and_clear(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "MAX_ITEMS", 3)
    monkeypatch.setattr(storage, "MAX_STORED_BYTES", 70)
    store = storage.ClipboardStore(tmp_path / "history.sqlite3", KEY)
    for value in ("first", "second", "third"):
        store.save(text_item(value), 7)
    entries = store.search("", 7)
    assert [item.preview for item in entries] == ["third", "second"]
    second = entries[1].id
    store.delete(second)
    assert store.fetch(second, 7) is None
    store.clear()
    store.save(text_item("later"), 7)
    assert store.fetch(second, 7) is None
    assert [item.preview for item in store.search("", 7)] == ["later"]


def test_lowering_retention_expires_only_items_beyond_the_new_cutoff(tmp_path):
    now = [0]
    store = storage.ClipboardStore(tmp_path / "history.sqlite3", KEY, now=lambda: now[0])
    store.save(text_item("old"), 7)
    now[0] += 2 * storage.DAY
    store.save(text_item("new"), 7)
    assert [entry.preview for entry in store.search("", 1)] == ["new"]


@pytest.mark.parametrize(("value", "kind"), [
    ("https://example.invalid/test?a=1", "link"), ("https://", "text"),
    ("javascript:example", "text"), ("  def example():\n    pass\n", "text"),
])
def test_link_classification_preserves_exact_text(value, kind):
    assert text_item(value) == Item(kind, value.encode())


def test_invalid_formats_are_rejected_before_saving_or_exporting(tmp_path):
    with pytest.raises(ClipboardError, match="invalid Unicode"):
        verify_item(Item("text", b"\xff"))
    with pytest.raises(ClipboardError, match="nonempty"):
        text_item(" ")
    with pytest.raises(ClipboardError, match="corrupt|unsupported"):
        verify_item(Item("image", b"<svg></svg>"))
    with pytest.raises(ConversionError, match="corrupt|unsupported"):
        convert_image(ClipboardImage(b"bad image"), tmp_path, "PNG")
    assert not list(tmp_path.iterdir())


def test_in_memory_clipboard_image_converts_to_distinct_heic_exports(app, tmp_path):
    if heif_encoder("HEIC") is None:
        pytest.skip("Working HEIC encoder unavailable")
    fixture = sample_image()
    source = ClipboardImage(fixture.data)
    first = convert_image(source, tmp_path, "HEIC")
    second = convert_image(source, tmp_path, "HEIC")
    assert first.output.name == "clipboard-image-converted.heic"
    assert second.output.name == "clipboard-image-converted-2.heic"
    with read_heif(first.output) as decoded:
        assert decoded.size == (20, 16)
        pixel = decoded.convert("RGBA").getpixel((10, 8))
        assert isinstance(pixel, tuple) and 120 <= pixel[3] <= 140
    assert source.data == fixture.data
    assert len(list(tmp_path.iterdir())) == 2


class _Data(bytes):
    def length(self):
        return len(self)


def _mac_kit(monkeypatch, source="com.example.editor"):
    app = SimpleNamespace(bundleIdentifier=lambda: source)
    workspace = SimpleNamespace(frontmostApplication=lambda: app)
    kit = SimpleNamespace(
        NSWorkspace=SimpleNamespace(sharedWorkspace=lambda: workspace),
        NSPasteboardAccessBehaviorAlwaysAllow=2,
        NSPasteboardTypeString="public.utf8-plain-text",
    )
    monkeypatch.setattr(mac, "import_module", lambda _name: kit)


def test_macos_voice_request_does_not_read_without_paste_permission(monkeypatch):
    _mac_kit(monkeypatch)
    board = Mock()
    board.accessBehavior.return_value = 0
    with pytest.raises(ClipboardError, match="Use Paste image"):
        mac.read_macos(set(), image_only=True, explicit=False, board=board)
    board.pasteboardItems.assert_not_called()


@pytest.mark.parametrize("kind", ["org.nspasteboard.ConcealedType", "org.nspasteboard.TransientType"])
def test_macos_markers_prevent_payload_reads(monkeypatch, kind):
    _mac_kit(monkeypatch)
    item = Mock()
    item.types.return_value = ["public.png", kind]
    board = Mock()
    board.pasteboardItems.return_value = [item]
    with pytest.raises(ClipboardError, match="marked private"):
        mac.read_macos(set(), image_only=True, explicit=True, board=board)
    item.dataForType_.assert_not_called()


def test_macos_known_excluded_source_and_stale_revision(monkeypatch):
    _mac_kit(monkeypatch)
    board = Mock()
    with pytest.raises(ClipboardError, match="excluded"):
        mac.read_macos({"com.example.editor"}, image_only=True, explicit=True, board=board)
    board.pasteboardItems.assert_not_called()
    item = Mock()
    item.types.return_value = ["public.utf8-plain-text"]
    item.dataForType_.return_value = _Data(b"fixture")
    board.pasteboardItems.return_value = [item]
    board.changeCount.side_effect = [1, 2]
    with pytest.raises(ClipboardError, match="changed"):
        mac.read_macos(set(), image_only=False, explicit=True, board=board)


@pytest.mark.parametrize(("owner", "foreground", "expected"), [
    ((9, "c:\\apps\\excluded.exe"), (9, "c:\\apps\\excluded.exe"), "excluded"),
    ((9, "c:\\apps\\approved.exe"), (10, "c:\\apps\\relay.exe"), "unapproved"),
    ((0, ""), (0, ""), "unapproved"),
])
def test_windows_source_policy_rejects_before_fetching_payload(monkeypatch, owner, foreground, expected):
    api = Mock()
    api.sequence.return_value = 2
    api.identity.side_effect = [owner, foreground]
    api.secure_focus.return_value = False
    monkeypatch.setattr(win, "_Clipboard", lambda: api)
    with pytest.raises(ClipboardError, match=expected):
        win.read_windows({"excluded.exe"}, image_only=False, recording_apps={"c:\\apps\\approved.exe"})
    api.check_markers.assert_not_called()
    api.read.assert_not_called()
    api.close.assert_called_once()


def test_windows_secure_focus_and_privacy_markers_stop_payload_reads(monkeypatch):
    api = Mock()
    api.sequence.return_value = 2
    api.identity.return_value = (9, "c:\\apps\\approved.exe")
    api.secure_focus.return_value = True
    monkeypatch.setattr(win, "_Clipboard", lambda: api)
    with pytest.raises(ClipboardError, match="protected"):
        win.read_windows(set(), image_only=False, recording_apps=set())
    api.secure_focus.return_value = False
    api.check_markers.side_effect = ClipboardError("marked private")
    with pytest.raises(ClipboardError, match="marked private"):
        win.read_windows(set(), image_only=False, recording_apps=set())
    api.read.assert_not_called()
    assert api.close.call_count == 2


@pytest.mark.parametrize(("text", "intent", "tool"), [
    ("Luma, convert the image I just copied to HEIC.", Intent.CLIPBOARD_HEIC, "clipboard-heic"),
    ("search clipboard for ticket", Intent.CLIPBOARD_SEARCH, "clipboard-search:ticket"),
    ("pause clipboard history", Intent.CLIPBOARD_PAUSE, "clipboard-pause"),
    ("resume clipboard history", Intent.CLIPBOARD_RESUME, "clipboard-resume"),
])
def test_commands_are_deterministic_and_do_not_log_query_or_claim_conversion(text, intent, tool):
    assert route_command(text).intent is intent
    called = []
    response = process_command(text, on_tool_opened=called.append)
    assert called == [tool]
    assert "converted" not in response.lower()


def test_missing_and_oversized_clipboard_queries_stay_in_the_local_tool():
    for query in ("", "x" * 300):
        command = route_command(f"search clipboard for {query}")
        assert command.intent is Intent.CLIPBOARD_SEARCH and command.target == query[:256]


def _wait_for_worker(panel):
    for _ in range(150):
        if not panel.busy:
            return
        QTest.qWait(10)
    pytest.fail("Clipboard worker did not finish")


def test_onboarding_restart_pause_and_shutdown_do_not_ingest_late_work(app, monkeypatch, tmp_path):
    settings = application_settings()
    db = storage.ClipboardStore(tmp_path / "history.sqlite3", KEY)
    gate, started = Event(), Event()
    requests = []

    def read(exclusions, **options):
        requests.append(options)
        started.set()
        gate.wait(3)
        return text_item("pending result")

    monkeypatch.setattr(clipboard_history, "read_current", read)
    host = QMainWindow()
    panel = clipboard_history.ClipboardHistoryPanel(settings, host, lambda: db)
    host.setCentralWidget(panel)
    host.show()
    try:
        panel.resume()
        panel.capture.click()
        assert not requests and panel.paused and not panel.enabled
        monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.No)
        panel.enable.click()
        assert not panel.enabled and panel.store is None
        monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes)
        panel.enable.click()
        assert panel.enabled and panel.paused
        restarted = clipboard_history.ClipboardHistoryPanel(settings, host, lambda: db)
        assert restarted.enabled and restarted.paused and restarted.store is None and restarted.listener is None
        panel.resume()
        assert not requests  # Manual import around consent does not sample the current clipboard.
        panel.capture.click()
        assert started.wait(1)
        panel.pause()
        gate.set()
        _wait_for_worker(panel)
        assert panel.pending is None and db.search("", 7) == []
        panel.resume()
        panel.capture.click()
        panel.shutdown()
        _wait_for_worker(panel)
        assert panel.paused and panel.listener is None and panel.pending is None
        assert db.search("", 7) == []
    finally:
        gate.set()
        panel.shutdown()
        _wait_for_worker(panel)
        host.close()


def test_denied_vault_keeps_history_off(app, monkeypatch):
    use_store = Mock(side_effect=ClipboardError("Vault unavailable"))
    host = QMainWindow()
    panel = clipboard_history.ClipboardHistoryPanel(application_settings(), host, use_store)
    host.setCentralWidget(panel)
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes)
    try:
        panel.enable.click()
        assert not panel.enabled and panel.paused and panel.store is None
        assert "store is unavailable" in panel.status.text()
    finally:
        panel.shutdown()
        host.close()


def test_windows_recording_cancels_on_session_suspend(app, monkeypatch, tmp_path):
    db = storage.ClipboardStore(tmp_path / "history.sqlite3", KEY)
    settings = application_settings()
    settings.setValue("clipboard/history_enabled", True)
    settings.setValue("clipboard/record_apps", r"C:\apps\editor.exe")
    monkeypatch.setattr(clipboard_history, "sys", SimpleNamespace(platform="win32"))
    binding = Mock()
    listener = Mock(return_value=binding)
    monkeypatch.setattr(win, "Listener", listener)
    gate, started = Event(), Event()

    def read(_exclusions, **options):
        if options["recording_apps"] == {r"c:\apps\editor.exe"} and not options["explicit"]:
            started.set()
        gate.wait(3)
        return text_item("late Windows capture")

    monkeypatch.setattr(clipboard_history, "read_current", read)
    host = QMainWindow()
    panel = clipboard_history.ClipboardHistoryPanel(settings, host, lambda: db)
    host.setCentralWidget(panel)
    host.show()
    try:
        panel.resume()
        _, clipboard_changed, session_suspended = listener.call_args.args
        assert panel._stop.isActive() and not panel.paused and not started.is_set()
        clipboard_changed()
        assert started.wait(1)
        session_suspended()
        assert panel.paused
        gate.set()
        _wait_for_worker(panel)
        binding.close.assert_called_once()
        assert panel.listener is None and db.search("", 7) == []
    finally:
        gate.set()
        panel.shutdown()
        _wait_for_worker(panel)
        host.close()


def test_windows_registration_failure_keeps_manual_import_available(app, monkeypatch, tmp_path):
    db = storage.ClipboardStore(tmp_path / "history.sqlite3", KEY)
    settings = application_settings()
    settings.setValue("clipboard/history_enabled", True)
    settings.setValue("clipboard/record_apps", r"C:\apps\editor.exe")
    monkeypatch.setattr(clipboard_history, "sys", SimpleNamespace(platform="win32"))
    listener = Mock(side_effect=ClipboardError("Windows session monitoring is unavailable"))
    monkeypatch.setattr(win, "Listener", listener)
    reader = Mock(return_value=text_item("manual Windows import"))
    monkeypatch.setattr(clipboard_history, "read_current", reader)
    host = QMainWindow()
    panel = clipboard_history.ClipboardHistoryPanel(settings, host, lambda: db)
    host.setCentralWidget(panel)
    host.show()
    try:
        panel.resume()
        assert not panel.paused and panel.capture.isEnabled() and panel.listener is None
        assert "Windows recording is unavailable" in panel.status.text()
        reader.assert_not_called()
        panel.capture.click()
        _wait_for_worker(panel)
        assert panel.pending == text_item("manual Windows import")
        assert db.search("", 7) == []
        panel.save.click()
        assert len(db.search("manual Windows import", 7)) == 1
    finally:
        panel.shutdown()
        _wait_for_worker(panel)
        host.close()


def test_unavailable_heic_reports_failure_before_clipboard_read(app, monkeypatch):
    reader = Mock(side_effect=AssertionError("Clipboard must not be read without a usable encoder"))
    monkeypatch.setattr(clipboard_history, "read_current", reader)
    center = CommandCenter()
    try:
        index = center.converter.format.findText("HEIC")
        if index >= 0:
            center.converter.format.removeItem(index)
        center.open_tool("clipboard-heic")
        assert "encoder is unavailable" in center.voice_status.text()
        assert center.clipboard_history is None
        reader.assert_not_called()
    finally:
        center.close()
