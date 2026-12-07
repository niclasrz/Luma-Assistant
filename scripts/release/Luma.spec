import os
import runpy
from pathlib import Path
from sysconfig import get_path

from PyInstaller.config import CONF
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules, copy_metadata

root = Path(SPECPATH).parents[1]
identity = os.environ.get("LUMA_SIGNING_IDENTITY")
datas = [
    (str(root / "src/luma/assets/luma_icon.png"), "luma/assets"),
    (str(root / "src/luma/assets/geist"), "luma/assets/geist"),
    (str(root / "src/luma/assets/sounds"), "luma/assets/sounds"),
    (str(root / "src/luma/audio/keywords.txt"), "luma/audio"),
    (str(root / "scripts/release/THIRD_PARTY_NOTICES.md"), "."),
    (str(root / "LICENSE"), "."),
    (str(root / "scripts/release/licenses"), "licenses"),
    (str(Path(get_path("stdlib")) / "LICENSE.txt"), "licenses"),
]
# An optional Google Desktop OAuth client, kept out of the repository, lets Connect open Google sign-in directly.
google_client = root / "src/luma/config/google_oauth_client.json"
if google_client.is_file():
    datas.append((str(google_client), "luma/config"))
binaries = []
hiddenimports = ["AVFoundation", "ApplicationServices", "HIServices", "CoreText", "CoreLocation", "Foundation", "Quartz", "AppKit", "objc", "mlx._reprlib_fix", "mlx.__array_api_info"]
hiddenimports += ["luma.screen.macos", "ScreenCaptureKit", "Vision", "CoreML", "EventKit"]
for package in ("mlx", "mlx_whisper", "mlx_lm", "sherpa_onnx", "llama_cpp"):
    datas += collect_data_files(package)
    binaries += collect_dynamic_libs(package)
for package in ("mlx_lm.models", "mlx_lm.tokenizer_utils", "mlx_lm.tool_parsers", "mlx_lm.chat_templates"):
    hiddenimports += collect_submodules(package, filter=lambda name: ".tests" not in name)
hiddenimports += collect_submodules(
    "scipy._external.array_api_compat.numpy", filter=lambda name: ".tests" not in name,
)
hiddenimports += ["llama_cpp", "llama_cpp.llama_chat_format"]
for package in ("llama-cpp-python", "diskcache", "mlx", "mlx-lm", "mlx-whisper", "transformers", "huggingface-hub", "tiktoken", "tokenizers", "safetensors", "numpy", "regex", "tqdm", "requests", "packaging", "pyyaml", "PySide6", "PySide6_Essentials", "PySide6_Addons", "shiboken6", "sounddevice", "sherpa-onnx-core", "sherpa-onnx", "pyobjc-core", "pyobjc-framework-Cocoa", "pyobjc-framework-CoreLocation", "pyobjc-framework-EventKit", "scipy", "rapidfuzz"):
    datas += copy_metadata(package)
# Freeze Whisper with the Python timestamp routines already used when its JIT is disabled.
prepare_whisper = runpy.run_path(str(root / "scripts/release/prepare_macos_whisper.py"))["prepare_whisper"]
whisper_overlay = prepare_whisper(Path(CONF["workpath"]) / "whisper-overlay")
a = Analysis(
    [str(root / "scripts/release/entry.py")], pathex=[str(whisper_overlay), str(root / "src")],
    binaries=binaries, datas=datas, hiddenimports=hiddenimports,
    excludes=[
        "torch", "tensorflow", "matplotlib", "pandas", "IPython", "pytest",
        "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets",
        "pillow_heif",  # The app uses the system HEIF codec. Do not redistribute the GPL wheel.
        "numba", "llvmlite",
    ],
)
# The Qt GUI hook picks up the optional GPL/commercial virtual keyboard.
# Luma uses the operating system's input methods and has no Qt keyboard UI.
a.binaries = [item for item in a.binaries if "qtvirtualkeyboard" not in item[0].casefold()]
a.datas = [item for item in a.datas if "qtvirtualkeyboard" not in item[0].casefold()]
# dyld can load libmlx.dylib from the bundle root or from mlx/lib.
# Expose the shader beside both locations without storing a second copy.
a.datas.append(("mlx.metallib", "mlx/lib/mlx.metallib", "SYMLINK"))
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [], exclude_binaries=True, name="LumaAssistant", console=False,
    target_arch="arm64", codesign_identity=identity, entitlements_file=str(root / "scripts/release/entitlements.plist"),
)
# Build the app bundle directly. A separate COLLECT duplicates its contents on disk.
app = BUNDLE(
    exe, a.binaries, a.datas, name="LumaAssistant.app", icon=str(root / "src/luma/assets/luma_icon.icns"),
    bundle_identifier="com.niclasrz.lumaassistant",
    info_plist={
        "CFBundleName": "LumaAssistant", "CFBundleDisplayName": "Luma Assistant",
        "CFBundleShortVersionString": "0.1.3", "CFBundleVersion": "5",
        "LSMinimumSystemVersion": "26.2", "NSHighResolutionCapable": True,
        "NSMicrophoneUsageDescription": "Luma records your voice when you use voice commands or enable wake-word listening.",
        "NSAppleEventsUsageDescription": "With Spotify connected, Luma can show and control your Spotify playback from the Dynamic Island.",
        "NSLocationUsageDescription": "Luma uses your approximate location to provide local weather when requested.",
        "NSLocationWhenInUseUsageDescription": "Luma uses your approximate location for local weather when requested.",
        "NSScreenCaptureUsageDescription": "Luma reads a single image of the window or screen you select for OCR or visual analysis.",
        "NSCalendarsFullAccessUsageDescription": "Luma reads your calendars to answer questions about your day and adds the events you approve.",
        "NSCalendarsUsageDescription": "Luma reads your calendars to answer questions about your day and adds the events you approve.",
    },
)
