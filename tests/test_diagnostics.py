from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import psutil
import pytest
from PySide6.QtTest import QTest

from luma.core.command import Intent
from luma.core.controller import process_command
from luma.diagnostics import Request, measure, parse
from luma.diagnostics.power import KeepAwake, PowerError
from luma.diagnostics.windows import WindowsLease
from luma.nlu.router import route_command


def never_cancel():
    return False


@pytest.mark.parametrize(("prompt", "kind"), [
    ("What’s using the most RAM?", "ram"),
    ("Why is my Mac running slowly?", "slow"),
    ("What’s draining my battery?", "battery"),
    ("How much free storage do I have?", "storage"),
    ("Keep the computer awake for two hours.", "keep"),
    ("Stop keeping my computer awake.", "stop"),
])
def test_diagnostics_are_interactive_and_deterministic(prompt, kind):
    routed = route_command(prompt)
    assert routed.intent is Intent.DIAGNOSTICS
    assert routed.target is not None
    request = parse(routed.target)
    assert request is not None and request.kind == kind
    if kind == "keep":
        assert request.seconds == 7200
    destination = Mock()
    process_command(prompt, on_tool_opened=destination)
    destination.assert_called_once_with(f"diagnostics:{routed.target}")


@pytest.mark.parametrize("command", [
    "keep my mac awake", "keep the computer awake indefinitely", "keep my computer awake for 0 hours",
    "keep my mac awake for 25 hours",
])
def test_indefinite_or_out_of_range_requests_have_no_duration(command):
    request = parse(command)
    assert request is not None and request.kind == "keep" and request.seconds is None


def test_missing_battery_returns_unavailable_without_sampling_processes(monkeypatch):
    sampling = Mock()
    monkeypatch.setattr(psutil, "sensors_battery", lambda: None, raising=False)
    monkeypatch.setattr(measure, "_activity", sampling)
    assert "did not report a battery" in measure.report("battery", never_cancel)
    sampling.assert_not_called()


def test_battery_estimate_and_cpu_are_labeled_separately(monkeypatch):
    monkeypatch.setattr(psutil, "sensors_battery", lambda: SimpleNamespace(percent=42, secsleft=5400, power_plugged=False),
                        raising=False)
    monkeypatch.setattr(measure, "platform", "win32")
    monkeypatch.setattr(measure, "_activity", lambda _cancelled: measure.Activity(
        34, 0.7, (("Renderer", 22),), None, None, 0, False,
    ))
    result = measure.report("battery", never_cancel)
    assert "Battery: 42%" in result and "OS estimate: 90 minutes" in result
    assert "Renderer 22%" in result
    assert "Exact energy use per process is unavailable" in result
    assert "health and cycle count were unavailable" in result
    assert "charging" not in result.lower()


def test_process_permission_errors_do_not_hide_accessible_memory(monkeypatch):
    def denied():
        raise psutil.AccessDenied(2)

    allowed = SimpleNamespace(pid=1, name=lambda: "Fixture", create_time=lambda: 100.0,
                              memory_info=lambda: SimpleNamespace(rss=125 * 1024 ** 2), oneshot=nullcontext)
    inaccessible = SimpleNamespace(pid=2, name=denied, create_time=lambda: 100.0, oneshot=nullcontext)
    process_iter = Mock(return_value=iter((allowed, inaccessible)))
    monkeypatch.setattr(psutil, "process_iter", process_iter)
    monkeypatch.setattr(psutil, "virtual_memory", denied)
    result = measure.report("ram", never_cancel)
    assert "Fixture 125 MiB" in result and "physical RAM was not reported" in result
    assert "one process was inaccessible" in result
    process_iter.cache_clear.assert_called_once()


def test_disk_permission_error_is_labeled(monkeypatch):
    monkeypatch.setattr(psutil, "disk_usage", Mock(side_effect=PermissionError("denied")))
    assert "could not be read" in measure.report("storage", never_cancel)


def test_diagnostics_cancellation_before_sampling(monkeypatch):
    measurement = Mock()
    monkeypatch.setattr(measure, "_activity", measurement)
    with pytest.raises(InterruptedError):
        measure.report("slow", lambda: True)
    measurement.assert_not_called()


class Schedule:
    def __init__(self):
        self.timers = []

    def __call__(self, seconds, callback):
        timer = Mock()
        self.timers.append((seconds, callback, timer))
        return timer


def test_keep_awake_expiry_cancellation_and_shutdown():
    created = [Mock(), Mock(), Mock()]
    notices = Mock()
    schedule = Schedule()
    control = KeepAwake(notices, Mock(side_effect=created), schedule, lambda: 1000)
    assert control.start(7200) == 8200
    duration, expire, first_timer = schedule.timers[0]
    assert duration == 7200
    expire()
    created[0].close.assert_called_once()
    first_timer.cancel.assert_called_once()
    notices.assert_called_with(None, "Keep Awake expired.")
    assert control.deadline is None

    control.start(60)
    assert control.stop()
    created[1].close.assert_called_once()
    schedule.timers[1][1]()
    created[1].close.assert_called_once()
    assert not control.stop()

    control.start(60)
    control.shutdown()
    created[2].close.assert_called_once()
    assert control.deadline is None


def test_new_generation_and_failed_requests_do_not_drop_active_lease():
    first, second = Mock(), Mock()
    notices = Mock()
    schedule = Schedule()
    acquire = Mock(side_effect=[first, PowerError("Native request denied."), second])
    control = KeepAwake(notices, acquire, schedule, lambda: 1000)
    with pytest.raises(PowerError, match="between"):
        control.start(0)
    acquire.assert_not_called()
    assert control.start(60) == 1060
    with pytest.raises(PowerError, match="denied"):
        control.start(120)
    assert control.deadline == 1060
    first.close.assert_not_called()
    assert control.start(120) == 1120
    first.close.assert_called_once()
    schedule.timers[0][1]()
    second.close.assert_not_called()
    control.shutdown()
    second.close.assert_called_once()


def test_unconfirmed_release_retries_while_status_stays_visible():
    lease = Mock()
    lease.close.side_effect = [PowerError("Native release not confirmed."), None]
    schedule = Schedule()
    notices = Mock()
    control = KeepAwake(notices, lambda _: lease, schedule, lambda: 1000)
    control.start(60)
    schedule.timers[0][1]()
    assert control.deadline == 1060 and schedule.timers[1][0] == 5
    assert "retry" in notices.call_args.args[1]
    schedule.timers[1][1]()
    assert control.deadline is None


def test_windows_clear_and_close_handle_once():
    clear, release = Mock(return_value=False), Mock(return_value=True)
    lease = WindowsLease(101, clear, release)
    lease.close()
    lease.close()
    clear.assert_called_once_with(101, 1)
    release.assert_called_once_with(101)


def test_typed_storage_report_and_shutdown_release_awake_status(app, monkeypatch):
    from luma.gui.window import LumaWindow
    from luma.paths import database_path
    from luma.search.catalog import save_folders

    report = Mock(return_value="Your home volume has 42 GiB free.")
    monkeypatch.setattr(measure, "report", report)
    monkeypatch.setattr(psutil, "sensors_battery", lambda: SimpleNamespace(power_plugged=True, percent=80))
    save_folders(database_path(), [], mode="off")
    window = LumaWindow()
    lease = Mock()
    schedule = Schedule()
    window._power = KeepAwake(window.keep_awake_changed.emit, lambda _: lease, schedule)
    try:
        window.show()
        window._show_command_center()
        center = window._command_center
        assert center is not None
        center.chat.question.setText("How much free storage do I have?")
        center.chat.send_button.click()
        for _ in range(100):
            QTest.qWait(10)
            if window._desktop_worker is None:
                break
        assert "42 GiB" in center.chat.orb_result.toPlainText()
        report.assert_called_once()

        center.chat.question.setText("Keep the computer awake for two hours.")
        center.chat.send_button.click()
        QTest.qWait(25)
        assert not window.keep_awake_label.isHidden()
        assert schedule.timers[0][0] == 7200
        window._quit_luma()
        lease.close.assert_called_once()
        assert window._power.deadline is None
    finally:
        window._quit_luma()
        for _ in range(150):
            QTest.qWait(10)
            if not window.isVisible():
                break



def test_temporary_session_keeps_display_option_and_ends_when_condition_changes(monkeypatch):
    from luma.diagnostics.power import Session

    monkeypatch.setattr(psutil, "sensors_battery", lambda: SimpleNamespace(power_plugged=True, percent=60))
    lease, changed = Mock(), Mock()
    schedule = Schedule()
    running = Mock(return_value=True)
    control = KeepAwake(changed, Mock(return_value=lease), schedule)
    session = Session(None, system=False, display=True, label="Converter", condition=running)
    control.start_session(session)
    assert control.session is session and control.deadline is None
    running.return_value = False
    schedule.timers[0][1]()
    lease.close.assert_called_once()
    assert control.session is None
    changed.assert_called_with(None, "Converter finished.")


def test_battery_cutoff_rejects_request_before_native_acquisition(monkeypatch):
    from luma.diagnostics.power import Session

    monkeypatch.setattr(psutil, "sensors_battery", lambda: SimpleNamespace(power_plugged=False, percent=24))
    acquire = Mock()
    control = KeepAwake(Mock(), acquire, Schedule())
    with pytest.raises(PowerError, match="25% cutoff"):
        control.start_session(Session(900, battery_minimum=25))
    acquire.assert_not_called()


def test_keep_awake_clarification_preserves_display_choice_and_consumes_once():
    from luma.core.clarification import clarifications

    send = Mock()
    process_command("Keep my Mac awake but turn off the display", on_tool_opened=send)
    pending = clarifications.current()
    assert pending is not None and isinstance(pending.established, Request)
    assert pending.established.display is False
    send.reset_mock()
    process_command("Two hours", on_tool_opened=send, clarification_token=pending.token)
    process_command("Two hours", on_tool_opened=send, clarification_token=pending.token)
    assert sum(call.args[0].startswith("diagnostics:") for call in send.call_args_list) == 1
