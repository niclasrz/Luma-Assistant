import subprocess
import sys
from pathlib import Path


def test_importing_the_desktop_leaves_optional_backends_unloaded():
    source = Path(__file__).resolve().parents[1] / "src"
    probe = """
import sys

import luma.gui.window
import luma.gui.command_center

optional = {
    'mlx', 'mlx_whisper', 'sherpa_onnx', 'faster_whisper', 'llama_cpp',
    'sounddevice', 'huggingface_hub', 'httpx', 'keyring', 'pillow_heif',
    'AVFoundation', 'CoreLocation', 'AppKit', 'Quartz',
    'luma.audio.macos_permissions', 'luma.audio.windows_stt',
    'luma.gui.macos_glass', 'luma.gui.windows_backdrop',
}
assert not (loaded := optional & sys.modules.keys()), sorted(loaded)
"""
    completed = subprocess.run(
        [sys.executable, "-c", probe], cwd=source, capture_output=True, text=True, timeout=30, check=False,
    )
    assert completed.returncode == 0, completed.stderr
