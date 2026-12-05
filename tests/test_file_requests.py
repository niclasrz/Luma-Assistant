"""Regression coverage for natural-language indexing, file search and file opening."""

import os
import sqlite3
import sys
import threading
import time
from datetime import date
from pathlib import Path
from unicodedata import normalize

import pytest

from luma.core import controller
from luma.core.command import Intent
from luma.nlu.router import route_command
from luma.search import catalog
from luma.search.matcher import AmbiguousFiles, search_files
from luma.search.query import parse_file_query


@pytest.fixture
def tree(tmp_path, monkeypatch):
    """An approved folder with duplicates, synonyms, nested folders and Unicode names."""
    monkeypatch.setattr(catalog, "SYSTEM", ())
    root = tmp_path / "home"
    days = {
        "Documents/Taxes/2025/Tax Return 2025.pdf": 20,
        "Documents/Taxes/Steuererklärung 2024.pdf": 10,
        "Documents/Bewerbung/CV_Niclas_2026.pdf": 15,
        "Documents/Bewerbung/Lebenslauf.docx": 1,
        "Documents/Archive/Introduction.docx": 2,
        "Desktop/Uni/Semester 3/Introduction.docx": 25,
        "Desktop/Uni/Semester 3/Introduction to Economics.pptx": 3,
        "Desktop/Uni/Präsentation Marketing.key": 4,
        "Downloads/invoice-1042.pdf": 29,
        "Downloads/Café Menü.pdf": 28,
        "Downloads/Report Q3.pdf": 30,
        normalize("NFD", "Documents/Übersicht Projekt.pdf"): 5,
    }
    for relative, day in days.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"%PDF-1.4\n")
        stamp = time.mktime((2026, 11, day, 9, 0, 0, 0, 0, -1))
        os.utime(path, (stamp, stamp))
    for relative in (".hidden/secret.txt", "node_modules/pkg/index.js", "Library/Application Support/app.sqlite"):
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_text("x")
    db = tmp_path / "luma.db"
    catalog.save_folders(db, [root])
    report = catalog.synchronize_report(db)
    assert report.files == len(days)
    return root, db


def names(search):
    return [match.path.name for match in search.matches]


@pytest.mark.parametrize(("text", "name", "kinds", "order"), [
    ("my CV", "CV", frozenset(), None),
    ("the file called Introduction", "Introduction", frozenset(), None),
    ("die Datei namens Introduction", "Introduction", frozenset(), None),
    ("meine Steuererklärung", "Steuererklärung", frozenset(), None),
    ("my latest PDF", "", frozenset({"pdf"}), "newest"),
    ("die neueste PDF-Datei", "", frozenset({"pdf"}), "newest"),
    ("my oldest invoice", "invoice", frozenset(), "oldest"),
    ("Tax Return 2025.pdf", "Tax Return 2025.pdf", frozenset(), None),
    ("\"Quarterly Plan\"", "Quarterly Plan", frozenset(), None),
])
def test_requests_reduce_to_a_file_name(text, name, kinds, order):
    query = parse_file_query(text)
    assert (query.name, order) == (name, query.order)
    assert kinds <= query.kinds


def test_date_phrases_keep_the_name():
    query = parse_file_query("the Laser 02 file from yesterday", today=date(2026, 11, 30))
    assert (query.name, query.day) == ("Laser 02", date(2026, 11, 29))


@pytest.mark.parametrize(("text", "opened"), [
    ("my CV", "CV_Niclas_2026.pdf"),
    ("meine Steuererklärung", "Steuererklärung 2024.pdf"),
    ("bitte meine Steuererklärung", "Steuererklärung 2024.pdf"),
    ("my latest PDF", "Report Q3.pdf"),
    ("die älteste PDF", "Übersicht Projekt.pdf"),
    ("Introduction to Economics", "Introduction to Economics.pptx"),
    ("cafe menu", "Café Menü.pdf"),
    ("ÜBERSICHT projekt", "Übersicht Projekt.pdf"),
    ("tax return 2025", "Tax Return 2025.pdf"),
    ("report", "Report Q3.pdf"),
    ("meine Präsentation", "Präsentation Marketing.key"),
    ("Introdution to Economics", "Introduction to Economics.pptx"),
])
def test_one_clearly_meant_file_opens_directly(tree, text, opened):
    _, db = tree
    search = search_files(text, db)
    assert search.direct is not None
    assert normalize("NFC", search.direct.path.name) == opened


@pytest.mark.parametrize(("text", "choices"), [
    # Duplicate names stay ambiguous; the longer title is listed after them.
    ("the file called Introduction", ["Introduction.docx", "Introduction.docx", "Introduction to Economics.pptx"]),
    # Only synonyms match, so both CVs are offered.
    ("my resume", ["CV_Niclas_2026.pdf", "Lebenslauf.docx"]),
    ("intro", ["Introduction to Economics.pptx", "Introduction.docx", "Introduction.docx"]),
])
def test_several_plausible_files_need_a_choice(tree, text, choices):
    _, db = tree
    search = search_files(text, db)
    assert search.direct is None
    assert sorted(names(search)) == sorted(choices)


def test_whole_words_beat_synonyms_but_synonyms_are_still_offered(tree):
    _, db = tree
    search = search_files("tax", db)
    assert search.direct is not None and search.direct.path.name == "Tax Return 2025.pdf"
    assert "Steuererklärung 2024.pdf" in [normalize("NFC", name) for name in names(search)]


def test_unrelated_or_short_requests_never_open_a_random_file(tree):
    _, db = tree
    for text in ("quarterly forecast", "x", "my spreadsheet", "Lasr.pdf"):
        search = search_files(text, db)
        assert search.direct is None, text


def test_hidden_cache_and_application_data_are_not_indexed(tree):
    _, db = tree
    with sqlite3.connect(db) as connection:
        indexed = {Path(row[0]).name for row in connection.execute("SELECT path FROM files")}
    assert not indexed & {"secret.txt", "index.js", "app.sqlite"}


def test_report_counts_new_renamed_deleted_and_nested_files(tree):
    root, db = tree
    (root / "Downloads/invoice-1042.pdf").unlink()
    (root / "Documents/Taxes/2025/Tax Return 2025.pdf").rename(root / "Documents/Taxes/2025/Tax Return final.pdf")
    (root / "Documents/Meetings/2026").mkdir(parents=True)
    (root / "Documents/Meetings/2026/Notes.txt").write_text("x")
    report = catalog.synchronize_report(db)
    assert (report.files, report.added, report.removed) == (12, 2, 2)
    assert search_files("tax return final", db).direct is not None
    assert "invoice-1042.pdf" not in names(search_files("invoice", db))
    again = catalog.synchronize_report(db)
    assert (again.added, again.removed, again.rescanned) == (0, 0, 0)
    (root / "Documents/Meetings/2026/Notes.txt").unlink()
    (root / "Documents/Meetings/2026").rmdir()
    assert catalog.synchronize_report(db).removed == 1


def test_restart_reuses_the_persisted_index_without_a_full_rescan(tree, monkeypatch):
    _, db = tree
    original = catalog.os.scandir
    scanned = []
    monkeypatch.setattr(catalog.os, "scandir", lambda path: (scanned.append(path), original(path))[1])
    report = catalog.synchronize_report(db)
    assert scanned == [] and report.rescanned == 0 and report.files == 12


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="needs POSIX permissions as a regular user")
def test_unreadable_folders_are_reported_on_every_update(tree):
    root, db = tree
    private = root / "Private"
    private.mkdir()
    (private / "diary.txt").write_text("x")
    private.chmod(0)
    try:
        first = catalog.synchronize_report(db)
        second = catalog.synchronize_report(db)
        assert first.inaccessible == second.inaccessible == (str(private),)
        assert second.rescanned == 0
        private.chmod(0o755)
        third = catalog.synchronize_report(db)
        assert third.inaccessible == () and third.added == 1
    finally:
        private.chmod(0o755)


def test_concurrent_updates_wait_for_each_other_and_can_be_cancelled(tree):
    _, db = tree
    with catalog._SYNC_LOCK:
        cancelled = catalog.synchronize_report(db, cancelled=lambda: True)
        assert cancelled.cancelled
        result: list[catalog.IndexReport] = []
        worker = threading.Thread(target=lambda: result.append(catalog.synchronize_report(db)))
        worker.start()
        time.sleep(0.2)
        assert result == []
    worker.join(5)
    assert result and not result[0].cancelled and result[0].files == 12


@pytest.mark.parametrize(("text", "mode"), [
    ("Index my files", "update"), ("Update my file index", "update"), ("Hey Luma, index my files.", "update"),
    ("Rebuild my file index", "rebuild"), ("refresh the search index", "update"),
    ("Aktualisiere meinen Dateiindex", "update"), ("Indiziere meine Dateien", "update"),
    ("Baue den Dateiindex neu auf", "rebuild"), ("Dateiindex aktualisieren", "update"),
])
def test_index_requests_route_to_the_index_action(text, mode):
    command = route_command(text)
    assert (command.intent, command.target) == (Intent.INDEX_FILES, mode)


@pytest.mark.parametrize(("text", "intent", "target"), [
    ("Find my tax document", Intent.SEARCH_FILES, "tax"),
    ("Find my CV", Intent.SEARCH_FILES, "cv"),
    ("Search for my presentation", Intent.SEARCH_FILES, "presentation"),
    ("Suche meine Präsentation", Intent.SEARCH_FILES, "präsentation"),
    ("Finde meine Steuererklärung", Intent.SEARCH_FILES, "steuererklärung"),
    ("Open my CV", Intent.OPEN_FILE, "my CV"),
    ("please open my latest PDF", Intent.OPEN_FILE, "my latest PDF"),
    ("Öffne bitte meine Steuererklärung", Intent.OPEN_FILE, "bitte meine Steuererklärung"),
    ("search for news about bern", Intent.UNKNOWN, None),
])
def test_search_and_open_phrasing(text, intent, target):
    command = route_command(text)
    assert (command.intent, command.target) == (intent, target)


@pytest.fixture
def actions(tree, monkeypatch):
    root, db = tree
    monkeypatch.setattr(controller, "database_path", lambda: db)
    monkeypatch.setattr(controller, "log_command", lambda **kwargs: None)
    opened: list[Path] = []
    monkeypatch.setattr(controller, "open_file_error", lambda path: opened.append(path))
    return root, db, opened


def test_open_reply_names_the_file_and_its_folder(actions, monkeypatch):
    root, _, opened = actions
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: root))
    reply = controller.process_command("Öffne meine Steuererklärung")
    assert opened == [root / "Documents/Taxes/Steuererklärung 2024.pdf"]
    assert reply == f"Opened Steuererklärung 2024.pdf from {Path('~', 'Documents', 'Taxes')}."


def test_open_reports_the_real_failure(actions, monkeypatch):
    monkeypatch.setattr(controller, "open_file_error", lambda path: f"Permission denied: {path}")
    assert controller.process_command("Open my CV").startswith("Permission denied: ")


def test_typed_and_spoken_duplicates_use_the_picker(actions):
    _, _, opened = actions
    with pytest.raises(AmbiguousFiles) as choice:
        controller.process_command("Open the file called Introduction", source="chat")
    assert choice.value.search.label == "Introduction" and len(choice.value.paths) == 3
    with pytest.raises(AmbiguousFiles):
        controller.process_command("Öffne die Datei namens Introduction", source="voice")
    assert opened == []


def test_missing_file_reply_explains_the_searched_scope(actions):
    reply = controller.process_command("Open quarterly forecast")
    assert reply.startswith("File not found: no indexed file matches “quarterly forecast” in your 1 approved folder")
    assert "(12 files)" in reply


def test_empty_or_unconfigured_index_is_explained(tmp_path, monkeypatch):
    db = tmp_path / "fresh.db"
    monkeypatch.setattr(controller, "database_path", lambda: db)
    monkeypatch.setattr(controller, "log_command", lambda **kwargs: None)
    assert "isn't set up yet" in controller.process_command("Open my CV")
    tools: list[str] = []
    reply = controller.process_command("Index my files", on_tool_opened=tools.append)
    assert "isn't set up yet" in reply and tools == ["index-setup"]
    catalog.save_folders(db, [], mode="custom")
    assert "isn't set up yet" in controller.process_command("Aktualisiere meinen Dateiindex")


def test_index_request_scans_and_reports(actions):
    root, _, _ = actions
    (root / "Downloads/New Slides.key").write_text("x")
    tools: list[str] = []
    reply = controller.process_command("Index my files", on_tool_opened=tools.append)
    assert reply.startswith("File index updated: 13 files in 1 approved folder (1 new, 0 removed).")
    assert tools == ["index-updated"]
    assert controller.process_command("Update my file index").endswith("(no changes since the last scan).")


def test_index_request_honours_cancellation(actions):
    checks = iter(range(1_000))

    def stop_after_start() -> bool:
        return next(checks) > 0

    with pytest.raises(InterruptedError):
        controller.process_command("Rebuild my file index", stop_requested=stop_after_start)


def _wait_until_idle(app, panel, timeout: float = 10.0) -> None:
    # Sleeping between event batches lets the worker thread take the GIL promptly.
    deadline = time.monotonic() + timeout
    while (panel.busy or panel.worker is not None) and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)
    app.processEvents()


def test_typed_ambiguous_open_shows_the_picker_instead_of_a_path_list(app, actions, monkeypatch):
    from luma.gui import chat_panel

    monkeypatch.setattr(chat_panel, "local_chat_reply", lambda *args, **kwargs: pytest.fail("model must not answer"))
    panel = chat_panel.ChatPanel()
    requested = []
    panel.files_requested.connect(requested.append)
    try:
        panel.question.setText("Open the file called Introduction")
        panel.send_button.click()
        _wait_until_idle(app, panel)
        assert len(requested) == 1 and len(requested[0].matches) == 3
        assert "3 files match “Introduction”. Choose one in the file picker." in panel.transcript.toPlainText()
    finally:
        panel.close()


def test_typed_index_request_runs_without_the_model(app, actions, monkeypatch):
    from luma.gui import chat_panel

    monkeypatch.setattr(chat_panel, "local_chat_reply", lambda *args, **kwargs: pytest.fail("model must not answer"))
    tools = []
    panel = chat_panel.ChatPanel(open_tool=tools.append)
    try:
        panel.question.setText("Aktualisiere meinen Dateiindex")
        panel.send_button.click()
        _wait_until_idle(app, panel)
        assert "File index updated: 12 files in 1 approved folder" in panel.transcript.toPlainText()
        assert tools == ["index-updated"]
    finally:
        panel.close()
