import json

import pytest

from luma.knowledge import ECB_SOURCE, Citation
from luma.memory.conversations import ConversationStore


def test_archive_restores_order_text_and_sources_and_skips_existing(tmp_path):
    origin = ConversationStore(tmp_path / "source.sqlite3")
    entry = origin.create("Zürich", first_message="EUR/CHF?")
    source = Citation("ECB reference rates", ECB_SOURCE)
    origin.append(entry.id, "assistant", "A saved observation.", citation=source)
    origin.append(entry.id, "user", "Thanks! 🧭")
    origin.create("Empty conversation")
    backup = tmp_path / "history.jsonl"
    with backup.open("wb") as stream:
        assert origin.write_archive(stream.write) == 2
    restored = ConversationStore(tmp_path / "restored.sqlite3")
    assert restored.restore_archive(backup) == (2, 0)
    assert restored.list_conversations() == origin.list_conversations()
    assert restored.messages(entry.id) == origin.messages(entry.id)
    restored.append(entry.id, "assistant", "Keep this new reply.")
    assert restored.restore_archive(backup) == (0, 2)
    assert restored.messages(entry.id)[-1].content == "Keep this new reply."


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ("remove footer", "incomplete"),
        ("unknown role", "unsupported message role"),
        ("foreign citation", "unsupported citation"),
    ],
)
def test_invalid_or_incomplete_archive_rolls_back(tmp_path, change, message):
    source = ConversationStore(tmp_path / "source.sqlite3")
    entry = source.create(first_message="Question")
    source.append(entry.id, "assistant", "Reply")
    lines = []
    source.write_archive(lines.append)
    if change == "remove footer":
        lines.pop()
    else:
        row = json.loads(lines[3])
        if change == "unknown role":
            row[1] = "system"
        else:
            row[-1] = ["Test", "https://example.invalid/"]
        lines[3] = json.dumps(row).encode() + b"\n"
    backup = tmp_path / "history.jsonl"
    backup.write_bytes(b"".join(lines))
    restored = ConversationStore(tmp_path / "restored.sqlite3")
    existing = restored.create(first_message="Keep")
    with pytest.raises(ValueError, match=message):
        restored.restore_archive(backup)
    assert restored.list_conversations() == [existing]


def test_cancelled_restore_rolls_back_conversations_already_read(tmp_path):
    origin = ConversationStore(tmp_path / "source.sqlite3")
    origin.create("First", first_message="An archived question")
    origin.create("Second")
    backup = tmp_path / "history.jsonl"
    with backup.open("wb") as stream:
        origin.write_archive(stream.write)
    restored = ConversationStore(tmp_path / "restored.sqlite3")
    checks = iter([False, False, True])
    with pytest.raises(InterruptedError):
        restored.restore_archive(backup, lambda: next(checks))
    assert restored.list_conversations() == []
