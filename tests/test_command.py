from luma.core.command import Command, Intent


def test_open_file_command():
    command = Command(
        intent=Intent.OPEN_FILE,
        target="Laser.pdf",
    )

    assert command.intent == Intent.OPEN_FILE
    assert command.target == "Laser.pdf"


def test_unknown_command_has_no_target():
    command = Command(
        intent=Intent.UNKNOWN
    )

    assert command.intent == Intent.UNKNOWN
    assert command.target is None