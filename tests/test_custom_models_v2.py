from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QSettings

from luma.ai import custom_models
from luma.ai.custom_models import CustomModelError, CustomProfile, ModelInfo


def test_model_reference_persistence_and_removal_never_delete_weights(tmp_path):
    path = tmp_path / "existing.gguf"
    path.write_bytes(b"local model fixture")
    settings_file = tmp_path / "luma.ini"
    settings = QSettings(str(settings_file), QSettings.Format.IniFormat)
    profile = CustomProfile("2" * 32, "Private model", str(path), "llama_cpp", 1024, "llama", 100, 4096)
    custom_models.write_profiles(settings, {profile.id: profile})
    custom_models.activate(settings, profile)
    assert custom_models.active(QSettings(str(settings_file), QSettings.Format.IniFormat)) == profile
    custom_models.activate(settings, None)
    custom_models.write_profiles(settings, {})
    assert path.is_file() and not custom_models.read_profiles(settings)


def test_model_limits_reject_unsuitable_and_low_memory_models(monkeypatch, tmp_path):
    file = tmp_path / "unsupported.bin"
    file.touch()
    with pytest.raises(CustomModelError, match="GGUF"):
        custom_models.inspect_model(file)
    monkeypatch.setattr(custom_models, "inspect_model", lambda _: ModelInfo("mlx", "qwen2", 1024**3, 2048))
    monkeypatch.setattr(custom_models.psutil, "virtual_memory", lambda: SimpleNamespace(available=100, total=8 * 1024**3))
    with pytest.raises(CustomModelError, match="needs about"):
        custom_models.check_resources(Path("/tmp"), "mlx", 1024)
