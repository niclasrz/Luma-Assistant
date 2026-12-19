from threading import Event
from time import sleep
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtTest import QTest

from luma.core.command import Intent
from luma.core.controller import process_command
from luma.gui import chat_panel, selected_text
from luma.gui.status_pill import Indication, Status, StatusPill
from luma.gui.window import LumaWindow
from luma.nlu.router import route_command
from luma.paths import application_settings, database_path
from luma.search.catalog import save_folders
from luma.selection import Capture, Source, shortcut
from luma.selection import Status as CaptureStatus


@pytest.mark.parametrize(("prompt", "intent"), [
    ("Hey Luma, clean up my Downloads folder.", Intent.MAINTENANCE),
    ("Luma, why is my Mac running slowly?", Intent.DIAGNOSTICS),
    ("Luma, explain what's on my screen.", Intent.SCREEN),
    ("Luma, convert the image I just copied to HEIC.", Intent.CLIPBOARD_HEIC),
    ("Summarize this selected paragraph.", Intent.SELECTED_SUMMARY),
    ("Put VS Code on the left and Brave on the right.", Intent.WINDOW),
    ("Keep the computer awake for two hours.", Intent.DIAGNOSTICS),
])
def test_keyboard_and_voice_use_the_same_validated_tool(prompt, intent):
    assert route_command(prompt).intent is intent
    typed, spoken = Mock(), Mock()
    assert process_command(prompt, source="text", on_tool_opened=typed) == process_command(
        prompt, source="voice", on_tool_opened=spoken,
    )
    assert typed.call_args is not None and typed.call_args == spoken.call_args


@pytest.fixture
def desktop(app):
    settings = application_settings()
    settings.setValue("feedback/sounds", False)
    save_folders(database_path(), [], mode="off")
    window = LumaWindow()
    try:
        window.show()
        yield window
    finally:
        window._quit_luma()
        for _ in range(120):
            QTest.qWait(10)
            if not window.isVisible():
                break


def test_native_shortcut_roles_use_distinct_ids_and_rejection_keeps_previous(desktop, monkeypatch):
    first, second = Mock(), Mock()
    native = Mock(side_effect=[first, second])
    monkeypatch.setattr(shortcut, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(shortcut, "_MacShortcut", native)
    desktop._set_panel_shortcut("Space")
    desktop._set_selection_shortcut("J")
    assert native.call_args_list[0].args[1] != native.call_args_list[1].args[1]
    native.side_effect = OSError("occupied")
    desktop._set_panel_shortcut("L")
    assert desktop._panel_key == "Space" and desktop._panel_shortcut_failed
    first.close.assert_not_called()
    desktop._set_panel_shortcut("")
    first.close.assert_called_once()


@pytest.mark.parametrize("approved", [True, False])
def test_voice_selection_summary_uses_approval_and_never_copies(desktop, monkeypatch, approved):
    source = Source("test.app", "Test Editor", 1)
    if approved:
        application_settings().setValue(selected_text.APPROVALS_KEY, [source.identifier])
    answer = Mock(return_value="An on-device summary.")
    monkeypatch.setattr(selected_text, "answer_selection", answer)

    def capture(policies, _cancelled, _provider=None):
        assert (source.identifier in policies) is approved
        return Capture(CaptureStatus.OK, "Synthetic paragraph", source) if approved else Capture(
            CaptureStatus.APP_APPROVAL, source=source,
        )

    monkeypatch.setattr(selected_text, "capture_selection", capture)
    desktop.manager.tool_requested.emit("selected-summary")
    for _ in range(100):
        QTest.qWait(10)
        if desktop._selection_worker is None and desktop._selection_answer is None and desktop._command_center is not None:
            break
    assert desktop._command_center is not None
    center = desktop._command_center
    assert center.is_selected(center.chat)
    if approved:
        assert center.chat.orb_result.toPlainText() == "An on-device summary."
        answer.assert_called_once()
    else:
        assert center.status_action.isVisible() and center.status_action.text() == "Approve"
        answer.assert_not_called()
        center.status_action.click()
        assert source.identifier in selected_text.approved_apps(application_settings())


def test_typed_summary_explains_empty_selection_in_assistant(desktop, monkeypatch):
    capture = Mock(return_value=Capture(CaptureStatus.EMPTY))
    monkeypatch.setattr(selected_text, "capture_selection", capture)
    desktop._show_command_center()
    center = desktop._command_center
    assert center is not None
    center.chat.question.setText("Summarize this selected paragraph.")
    center.chat.send_button.click()
    for _ in range(100):
        QTest.qWait(10)
        if desktop._selection_worker is None:
            break
    capture.assert_called_once()
    assert "No text selected" in center.chat.orb_result.toPlainText()



def test_typed_indexed_open_skips_the_model(app, monkeypatch):
    command = Mock(return_value="Opened approved file.")
    monkeypatch.setattr(chat_panel, "process_command", command)
    model = Mock(side_effect=AssertionError("The model must not handle an open action"))
    monkeypatch.setattr(chat_panel, "local_chat_reply", model)
    panel = chat_panel.ChatPanel()
    try:
        panel.question.setText("Open approved.txt")
        panel.send_button.click()
        for _ in range(100):
            QTest.qWait(10)
            if not panel.busy:
                break
        assert command.call_args.args == ("Open approved.txt",)
        assert command.call_args.kwargs["source"] == "chat"
        assert "Opened approved file." in panel.transcript.toPlainText()
        model.assert_not_called()
    finally:
        panel.close()


def test_notch_flushes_latest_rate_limited_progress(app):
    renderer = Mock()
    renderer.present.return_value = True
    pill = StatusPill(renderer)
    try:
        pill.begin("image", Status.CONVERTING, 0, 4)
        pill.begin("image", Status.CONVERTING, 1, 4)
        pill.begin("image", Status.CONVERTING, 2, 4)
        assert pill._progress.isActive()
        QTest.qWait(360)
        renderer.present.assert_called_with(Indication(Status.CONVERTING, 2, 4))
        pill.finish("image", Status.CONVERTED)
        assert not pill._progress.isActive()
    finally:
        pill.close()


def test_desktop_voice_result_replaces_thinking_even_with_sticky_orb_response(desktop):
    renderer = Mock()
    renderer.present.return_value = True
    desktop._notch = StatusPill(renderer, desktop)
    desktop.response_seconds = 0
    desktop._desktop_voice = True
    desktop.manager.processing_started.emit()
    renderer.present.assert_called_with(Indication(Status.RECOGNIZING))
    desktop._desktop_result("Synthetic completed action", "")
    renderer.present.assert_called_with(Indication(Status.READY))
    assert desktop._notch._expiry.isActive()


def test_shutdown_cancels_active_desktop_work(desktop, monkeypatch):
    from luma.diagnostics import measure

    started, stopped = Event(), Event()

    def report(_kind, cancelled):
        started.set()
        while not cancelled():
            sleep(0.01)
        stopped.set()
        raise InterruptedError

    monkeypatch.setattr(measure, "report", report)
    desktop._start_desktop_action("diagnostics:why is my mac running slowly")
    assert started.wait(2)
    desktop._quit_luma()
    for _ in range(200):
        QTest.qWait(10)
        if not desktop.isVisible():
            break
    assert stopped.is_set() and desktop._desktop_worker is None and not desktop.isVisible()
