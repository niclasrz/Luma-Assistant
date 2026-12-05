"""Standalone subsystem probe, invoked only by the release entry point."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory


def smoke(output: str) -> None:
    import mlx.core as mx  # pyright: ignore[reportMissingImports]
    import sherpa_onnx
    import sounddevice
    from PySide6.QtCore import QSettings, QStandardPaths, QTimer
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication

    from luma.audio.microphone import get_input_devices
    from luma.core.controller import process_command
    from luma.gui.window import LumaWindow
    from luma.location.macos import CLLocationManager
    from luma.models import QWEN, WHISPER, installed_model, wake_directory
    from luma.paths import (
        APPLICATION_NAME,
        application_settings,
        data_directory,
        database_path,
        resource_path,
    )
    from luma.search.catalog import save_folders
    from luma.services.logger import log_path
    from luma.weather.open_meteo import OpenMeteoProvider
    from luma.weather.provider import WeatherError

    results = {}
    app = QApplication([])
    app.setApplicationName(APPLICATION_NAME)
    results["resources"] = not QIcon(str(resource_path("assets", "luma_icon.png"))).isNull()
    results["keywords"] = resource_path("audio", "keywords.txt").is_file()
    results["metal"] = mx.metal.is_available()
    results["mlx_evaluation"] = (mx.array([1, 2]) + 1).tolist() == [2, 3]
    results["portaudio"] = sounddevice.get_portaudio_version()[0]
    results["microphones"] = len(get_input_devices())
    results["core_location"] = str(CLLocationManager.authorizationStatus())
    results["sherpa"] = sherpa_onnx.__version__
    for model in (WHISPER, QWEN):
        try:
            results[model] = str(installed_model(model))
        except FileNotFoundError as error:
            results[model] = str(error)
    try:
        results["wake"] = str(wake_directory())
    except FileNotFoundError as error:
        results["wake"] = str(error)
    try:
        results["weather_public_zurich"] = len(OpenMeteoProvider().get_weather(47.37, 8.54))
    except WeatherError as error:
        results["weather_error"] = str(error)
    with TemporaryDirectory(prefix="luma-runtime-smoke-") as temporary:
        root = Path(temporary)
        QStandardPaths.writableLocation = lambda _location: str(root)
        QSettings.setDefaultFormat(QSettings.Format.IniFormat)
        QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(root))
        QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.SystemScope, str(root / "system"))
        settings = application_settings()
        settings.setValue("feedback/sounds", False)
        settings.sync()
        save_folders(database_path(), [], mode="custom")
        results["isolated_data"] = data_directory().is_relative_to(root)
        results["calculator"] = process_command("calculate 8 + 4") == "Result: 12"
        results["logs"] = log_path().is_relative_to(root) and log_path().is_file()
        window = LumaWindow()
        window.show()
        QTimer.singleShot(500, window._quit_luma)
        QTimer.singleShot(10000, lambda: app.exit(2))
        code = app.exec()
        results["gui_shutdown"] = code == 0 and window._shutdown_complete
    Path(output).write_text(json.dumps(results, indent=2), encoding="utf-8")
    if not all(results[key] for key in (
        "resources", "keywords", "calculator", "logs", "isolated_data", "metal", "mlx_evaluation", "gui_shutdown",
    )):
        raise SystemExit(1)
