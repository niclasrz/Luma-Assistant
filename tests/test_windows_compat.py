"""Focused Windows tests. Also run all platform-neutral tests in CI."""

import os
import sys
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QSettings

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows-only integration checks")


def test_windows_open_uses_default_application(tmp_path, monkeypatch):
    from luma.actions.files import open_file_error

    document = tmp_path / "my document.txt"
    document.write_text("Luma", encoding="utf-8")
    opened = []
    monkeypatch.setattr(os, "startfile", lambda path: opened.append(path))
    assert open_file_error(document) is None
    assert opened == [str(document)]


def test_windows_open_rejects_missing_file(tmp_path, monkeypatch):
    from luma.actions.files import open_file_error

    opened = []
    monkeypatch.setattr(os, "startfile", lambda path: opened.append(path))
    error = open_file_error(tmp_path / "missing.pdf")
    assert error is not None and "no longer exists" in error
    assert not opened


def test_windows_ai_factory_does_not_import_mlx():
    from luma.ai.config import DEFAULT_AI_CONFIG
    from luma.ai.factory import create_backend
    from luma.ai.gguf_backend import GGUFBackend

    assert DEFAULT_AI_CONFIG.backend == "llama_cpp"
    assert isinstance(create_backend(), GGUFBackend)


def test_windows_location_uses_saved_coordinates(tmp_path):
    from luma.location.provider import LocationError
    from luma.location.windows import WindowsLocationProvider

    settings = QSettings(str(tmp_path / "preferences.ini"), QSettings.Format.IniFormat)
    settings.setValue("weather_latitude", "47.57")
    settings.setValue("weather_longitude", "8.52")
    location = WindowsLocationProvider(settings).get_location()
    assert (location.latitude, location.longitude) == (47.57, 8.52)
    settings.setValue("weather_latitude", "95")
    with pytest.raises(LocationError):
        WindowsLocationProvider(settings).get_location()


def test_windows_stt_uses_a_local_model_only(monkeypatch, tmp_path):
    import numpy as np

    from luma.audio import windows_stt

    calls = []

    class FakeModel:
        def transcribe(self, audio, **kwargs):
            calls.append(kwargs)
            return [SimpleNamespace(text=" Calculate 3 + 4 ")], SimpleNamespace(language="en")

    monkeypatch.setattr(windows_stt, "_load_model", lambda: FakeModel())
    assert windows_stt.transcribe_windows_audio(np.zeros(16000, dtype=np.float32)) == "Calculate 3 + 4"
    assert calls == [{"language": None, "beam_size": 5}]


def test_windows_installer_never_downloads_inference_model(monkeypatch):
    from luma import windows_models

    options = []
    def missing(*args, **kwargs):
        options.append(kwargs)
        raise FileNotFoundError("Not installed")

    monkeypatch.setattr(windows_models, "snapshot_download", missing)
    with pytest.raises(FileNotFoundError):
        windows_models.installed_model(windows_models.WHISPER)
    assert options and options[0]["local_files_only"] is True


def test_windows_root_rejects_system_directories():
    from luma.search.catalog import ENTIRE_ROOT, SYSTEM, allowed_directory

    assert not allowed_directory(ENTIRE_ROOT)
    assert all(not allowed_directory(directory) for directory in SYSTEM)


def test_luma_assistant_storage_and_settings_are_separate(monkeypatch, tmp_path):
    from luma import paths
    from luma.gui.window_settings import WindowSettings
    from luma.location.windows import WindowsLocationProvider

    monkeypatch.setattr(paths.QStandardPaths, "writableLocation", lambda kind: str(tmp_path))
    assert paths.data_directory() == tmp_path / "Luma-Assistant"
    assert paths.database_path() == tmp_path / "Luma-Assistant" / "luma.db"
    settings = WindowSettings().settings
    assert settings.organizationName() == "Luma Assistant"
    assert settings.applicationName() == "Luma Assistant"
    weather_settings = WindowsLocationProvider().settings
    assert weather_settings.organizationName() == "Luma Assistant"
    assert weather_settings.applicationName() == "Luma Assistant"
