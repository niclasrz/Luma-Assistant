"""Opening converter is a built-in action, not file searching."""

from luma.core.command import Intent
from luma.core.controller import process_command
from luma.nlu.router import route_command


def test_converter_command_in_english_and_german():
    for text in ("Open converter", "Luma, open converter", "Hey Luma open converter", "Öffne Konverter", "Open the converter!"):
        assert route_command(text).intent is Intent.OPEN_CONVERTER


def test_converter_action_opens_integrated_tool_without_model(monkeypatch):
    from luma.core import controller
    monkeypatch.setattr(controller, "get_interpreter", lambda: (_ for _ in ()).throw(AssertionError("Model must not load")))
    opened = []
    assert process_command("open converter", on_tool_opened=opened.append) == "Opened Luma Converter."
    assert opened == ["converter"]


def test_converter_command_in_cli_explains_ui_requirement():
    assert "desktop" in process_command("open converter").lower()


def test_unrecognized_open_still_targets_indexed_files():
    assert route_command("open Report.pdf").intent is Intent.OPEN_FILE
