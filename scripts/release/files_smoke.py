"""Exercise file indexing, search and native opening in the packaged app with disposable data.

The configuration names an isolated state directory, a disposable fixture tree in the home
folder and the phase. Phase 1 indexes, opens, disambiguates, changes the fixture and updates
the index. Phase 2 is a fresh process on the same state and checks persistence after a restart.
"""

import json
import os
import re
import sqlite3
import subprocess
import time
from pathlib import Path
from unicodedata import normalize


def _viewer_has(path: Path, timeout: float = 12.0) -> bool:
    """Whether Preview or TextEdit holds the file, which shows the OS really opened it."""
    wanted = normalize("NFC", str(path))
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        raw = subprocess.run(
            ["/usr/sbin/lsof", "-Fn", "-c", "Preview", "-c", "TextEdit"], capture_output=True, check=False,
        ).stdout
        # lsof prints bytes it considers unprintable, such as combining accents, as \xNN.
        listing = re.sub(rb"\\x([0-9a-f]{2})", lambda byte: bytes([int(byte[1], 16)]), raw).decode("utf-8", "replace")
        if any(normalize("NFC", line[1:]) == wanted for line in listing.splitlines() if line.startswith("n")):
            return True
        time.sleep(0.25)
    return False


def files_smoke(config_file: str) -> None:
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication, QMessageBox
    from smoke_pdf import write_searchable_pdf

    from luma import paths
    from luma.core.controller import process_command
    from luma.gui import window as desktop
    from luma.gui.file_selection import FileSelectionDialog
    from luma.search.catalog import indexed_count, save_folders, synchronize_report
    from luma.search.matcher import AmbiguousFiles

    config = json.loads(Path(config_file).read_text(encoding="utf-8"))
    state, fixture, phase = Path(config["state"]), Path(config["fixture"]), int(config["phase"])
    output = Path(config["output"])
    app = QApplication([])
    app.setApplicationName(paths.APPLICATION_NAME)
    state.mkdir(parents=True, exist_ok=True)
    paths.QStandardPaths.writableLocation = lambda _location: str(state)
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(state))
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.SystemScope, str(state / "system"))
    settings = paths.application_settings()
    settings.setValue("feedback/sounds", False)
    settings.sync()
    QMessageBox.information = lambda *args, **kwargs: QMessageBox.StandardButton.Ok
    db = paths.database_path()
    results: dict[str, object] = {"phase": phase, "isolated_data": db.is_relative_to(state)}
    checks: dict[str, bool] = {}
    conversation: list[dict[str, str]] = []
    searches: list[dict[str, object]] = []

    def last_response() -> str:
        return window._last_response or ""

    def wait(condition, timeout: float = 30.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            app.processEvents()
            if condition():
                return True
            time.sleep(0.02)
        app.processEvents()
        return bool(condition())

    if phase == 1:
        save_folders(db, [fixture], mode="custom")
    else:
        before = indexed_count(db)
        report = synchronize_report(db)
        results["restart_count_before"] = before
        results["restart_report"] = {"files": report.files, "rescanned": report.rescanned,
                                     "unchanged": report.unchanged}
        checks["restart_index_persisted"] = before == config["expected_after_update"] == report.files
        # Only the directory that cannot be read is retried; nothing unchanged is rescanned.
        checks["restart_no_full_rescan"] = report.rescanned == 0 and report.unchanged > 0

    window = desktop.LumaWindow()
    window.show()
    window._show_command_center()
    center = window._command_center
    if center is None:
        raise RuntimeError("Could not open the packaged command center")
    chat = center.chat

    def ask(text: str, timeout: float = 60.0) -> str:
        before = chat.transcript.toPlainText()
        chat.question.setText(text)
        chat.send_button.click()
        wait(lambda: chat.worker is not None or chat.transcript.toPlainText() != before, 2)
        wait(lambda: not chat.busy and chat.worker is None, timeout)
        added = chat.transcript.toPlainText().removeprefix(before)
        reply = added.rsplit("Luma: ", 1)[-1].strip()
        conversation.append({"ask": text, "reply": reply, "status": chat.status.text()})
        return reply

    def choose(path_part: str | None) -> list[str]:
        """Pick a row in the file picker, or cancel it, and return the rows it offered."""
        if not wait(lambda: window._file_dialog is not None, 10):
            return []
        dialog = window._file_dialog
        assert isinstance(dialog, FileSelectionDialog)
        rows = [str(match.path) for match in dialog.visible_matches]
        if path_part is None:
            dialog.reject()
        else:
            for index in range(dialog.files.topLevelItemCount()):
                item = dialog.files.topLevelItem(index)
                if item is not None and path_part in str(dialog.visible_matches[index].path):
                    dialog.files.setCurrentItem(item)
                    break
            dialog.accept()
            wait(lambda: window.file_worker is None and last_response().startswith(("Opened", "File", "Perm")), 15)
        wait(lambda: window._file_dialog is None, 5)
        return rows

    wait(lambda: window.index_manager.worker is None, 60)
    if phase == 1:
        reply = ask("Index my files")
        checks["index_reports_files"] = reply.startswith("File index updated: 12 files in 1 approved folder")
        checks["index_reports_inaccessible"] = (
            f"1 folder could not be read (permission denied): ~/{(fixture / 'Private').relative_to(Path.home())}."
            in reply)
        with sqlite3.connect(db) as connection:
            indexed = [Path(row[0]).name for row in connection.execute("SELECT path FROM files")]
        checks["index_skips_sensitive_and_hidden"] = not {"secret.txt", "app.sqlite", "index.js"} & set(indexed)

        reply = ask("Open my latest PDF")
        checks["latest_pdf"] = reply == "Opened Report Q3.pdf from ~/" + str(
            (fixture / "Downloads").relative_to(Path.home())) + "." and _viewer_has(fixture / "Downloads/Report Q3.pdf")

        reply = ask("Öffne meine Steuererklärung")
        tax = fixture / "Documents/Taxes/Steuererklärung 2024.pdf"
        checks["german_open"] = reply.startswith("Opened Steuererklärung 2024.pdf from ~/") and _viewer_has(tax)

        reply = ask("Open the file called Introduction")
        rows = choose("Semester 3")
        checks["duplicate_disambiguation"] = (
            reply == "3 files match “Introduction”. Choose one in the file picker."
            and len(rows) == 3 and sum(row.endswith("/Introduction.pdf") for row in rows) == 2
        )
        chosen = fixture / "Desktop/Uni/Semester 3/Introduction.pdf"
        results["picker_reply"] = last_response()
        checks["picker_opens_chosen_file"] = (
            last_response().startswith("Opened Introduction.pdf from ~/") and "Semester 3" in last_response()
            and _viewer_has(chosen)
        )

        reply = ask("Open my CV")
        checks["cv_opens_named_file"] = reply.startswith("Opened CV_Niclas_2026.pdf from ~/") and _viewer_has(
            fixture / "Documents/Bewerbung/CV_Niclas_2026.pdf")

        reply = ask("Open my resume")
        rows = choose(None)
        checks["synonyms_offer_choice"] = reply.startswith("2 files match “resume”") and {
            Path(row).name for row in rows} == {"CV_Niclas_2026.pdf", "Lebenslauf.txt"}

        reply = ask("open cafe menu")
        checks["accent_insensitive_open"] = reply.startswith("Opened Café Menü.pdf") and _viewer_has(
            fixture / "Downloads/Café Menü.pdf")

        reply = ask("Open Übersicht Projekt")
        nfd = next(path for path in (fixture / "Documents").iterdir() if path.name.startswith("Ü"))
        checks["decomposed_unicode_name"] = reply.startswith("Opened Übersicht Projekt.pdf") and _viewer_has(nfd)

        reply = ask("Open quarterly forecast")
        checks["not_found_is_explained"] = reply.startswith(
            "File not found: no indexed file matches “quarterly forecast” in your 1 approved folder (12 files)")

        for text, expected in (("Find my tax document", {"Tax Return 2025.pdf", "Steuererklärung 2024.pdf"}),
                               ("Suche meine Präsentation", {"Präsentation Marketing.key"})):
            chat.question.setText(text)
            chat.send_button.click()
            wait(lambda: center.files.results.count() > 0 and not center.files.busy, 15)
            names = {center.files.results.item(row).data(256).name for row in range(center.files.results.count())}
            searches.append({"ask": text, "files": sorted(names),
                                                       "status": center.files.status.text()})
            checks[f"search: {text}"] = expected <= names and center.is_selected(center.files)
            center.files.results.clear()
            center.select(center.chat)

        # Rename, delete and add files, then update incrementally.
        (fixture / "Documents/Taxes/2025/Tax Return 2025.pdf").rename(
            fixture / "Documents/Taxes/2025/Tax Return 2025 final.pdf")
        (fixture / "Downloads/invoice-1042.pdf").unlink()
        (fixture / "Documents/Meetings").mkdir()
        notes = fixture / "Documents/Meetings/Meeting Notes.pdf"
        write_searchable_pdf(notes)
        older = time.mktime((2026, 11, 2, 9, 0, 0, 0, 0, -1))
        os.utime(notes, (older, older))
        reply = ask("Aktualisiere meinen Dateiindex")
        checks["incremental_update"] = reply.startswith("File index updated: 12 files in 1 approved folder (2 new, 2 removed)")
        reply = ask("Update my file index")
        checks["unchanged_update"] = "no changes since the last scan" in reply
        reply = ask("Open tax return 2025 final")
        checks["renamed_file_opens"] = reply.startswith("Opened Tax Return 2025 final.pdf") and _viewer_has(
            fixture / "Documents/Taxes/2025/Tax Return 2025 final.pdf")
        reply = ask("Open invoice 1042")
        checks["deleted_file_not_opened"] = reply.startswith("File not found")
        try:
            process_command("Öffne die Datei namens Introduction", source="voice")
            checks["voice_uses_picker"] = False
        except AmbiguousFiles as choice:
            checks["voice_uses_picker"] = len(choice.paths) == 3
        results["expected_after_update"] = indexed_count(db)
    else:
        reply = ask("Open my latest PDF")
        checks["restart_latest_pdf"] = reply.startswith("Opened Report Q3.pdf") and _viewer_has(
            fixture / "Downloads/Report Q3.pdf")
        reply = ask("Open meeting notes")
        checks["restart_new_file_opens"] = reply.startswith("Opened Meeting Notes.pdf from ~/") and _viewer_has(
            fixture / "Documents/Meetings/Meeting Notes.pdf")
        reply = ask("Open the file called Introduction")
        checks["restart_disambiguation"] = len(choose(None)) == 3 and reply.startswith("3 files match")

    window._quit_luma()
    wait(lambda: window._shutdown_complete, 20)
    checks["gui_shutdown"] = window._shutdown_complete
    results["conversation"] = conversation
    results["searches"] = searches
    results["checks"] = checks
    results["passed"] = all(checks.values())
    output.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    raise SystemExit(0 if results["passed"] else 1)
