"""Exercise the packaged orb and command center with disposable local data."""

import json
import time
from pathlib import Path
from tempfile import TemporaryDirectory


def desktop_smoke(output: str) -> None:
    from PIL import Image
    from PySide6.QtCore import QSettings, QTimer
    from PySide6.QtWidgets import QApplication

    from luma import paths
    from luma.gui import window as desktop
    from luma.search.catalog import save_folders

    app = QApplication([])
    app.setApplicationName(paths.APPLICATION_NAME)
    with TemporaryDirectory(prefix="luma-desktop-smoke-") as temporary:
        root = Path(temporary)
        paths.QStandardPaths.writableLocation = lambda _location: str(root)
        QSettings.setDefaultFormat(QSettings.Format.IniFormat)
        QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(root))
        save_folders(paths.database_path(), [], mode="custom")

        window = desktop.LumaWindow()
        window.show()
        window._show_command_center()
        center = window._command_center
        if center is None or not center.isVisible():
            raise RuntimeError("Could not open the packaged command center")

        # A live-data question exercises the offline chat path and SQLite
        # without installing a model or making a network request.
        center.chat.question.setText("What is the current population?")
        center.chat.send_button.click()
        center.show_converter()
        source = root / "sample.png"
        Image.new("RGB", (24, 16), "blue").save(source)
        original = source.read_bytes()
        center.converter.add_files([source])
        center.converter.format.setCurrentText("PNG")
        center.converter.folder.setText(str(root / "exports"))
        center.converter.convert_button.click()

        deadline = time.monotonic() + 15
        while center.busy and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)

        conversation_id = center.chat.active_id
        messages = center.chat.store.messages(conversation_id) if conversation_id is not None else []
        converted = root / "exports" / "sample-converted.png"
        image_ok = False
        if converted.is_file():
            with Image.open(converted) as image:
                image_ok = image.size == (24, 16) and image.format == "PNG"
        results = {
            "conversation_roundtrip": [message.role for message in messages] == ["user", "assistant"]
            and "cannot verify" in messages[-1].content,
            "conversion": image_ok and source.read_bytes() == original,
        }
        QTimer.singleShot(0, window._quit_luma)
        QTimer.singleShot(10000, lambda: app.exit(2))
        code = app.exec()
        results["shutdown"] = code == 0 and window._shutdown_complete and not center.busy

        Path(output).write_text(json.dumps(results, indent=2), encoding="utf-8")
        if not all(results.values()):
            raise SystemExit(1)
