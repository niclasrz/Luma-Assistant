# Development setup

Luma Assistant is under active development. It is not yet a signed or notarized public release.

## Clone to the Mac desktop

```bash
cd ~/Desktop
git clone https://github.com/niclasrz/Luma-Assistant.git
cd Luma-Assistant
```

This creates `~/Desktop/Luma-Assistant` on the machine where you run the command. It does not touch the existing `~/Desktop/Luma` checkout.

## Run from source on macOS

Install Python 3.12 and the platform's audio dependencies, then:

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
python -m luma.gui.window
```

Run the terminal interface with `python -m luma.main`.

## Run from source on Windows

With Python 3.12 (64-bit) installed:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m luma.gui.window
```

## Tests

```bash
python -m pytest -q
python -m ruff check .
python -m pyright
```

Windows GitHub Actions runs the automated suite offscreen, then launches the packaged preview with the native Windows Qt plugin and captures the panel. The workflow tests the separately installed HEIF codec after packaging. Microphone permissions, recording devices, and model downloads still need checks on a physical Windows computer.

## Build a local macOS package

On Apple Silicon, install the release lockfile into the development environment, then build and verify an ad-hoc signed app:

```bash
python -m pip install -r scripts/release/requirements-arm64.lock
scripts/release/build.sh --local
python scripts/release/release.py verify --local
dist/LumaAssistant.app/Contents/MacOS/LumaAssistant --release-smoke build/release/smoke.json
python scripts/release/release.py dmg --local
```

The app declares macOS 26.2 as its minimum. Launch `dist/LumaAssistant.app` from Finder and click the orb to test its microphone permission. The app requests access before opening the audio stream and can quit while the prompt is pending. Source launches can inherit a different macOS permission identity. Developer ID signing and notarization are required for public distribution.

## Interaction feedback

In the Luma panel, open **Settings** to adjust interaction sounds, preview the volume, or turn on **Quiet mode**. Startup, shutdown, responses and finished jobs have short tones. Playback uses the system audio output and skips regular cues during spoken replies and command capture.

Wake and listening tones are a separate option because the microphone can pick up speaker audio. Optional trackpad feedback on macOS uses the system performer and depends on the input device. [Qt sound effects](https://doc.qt.io/qt-6/qsoundeffect.html) [AppKit haptic feedback](https://developer.apple.com/documentation/appkit/nshapticfeedbackmanager/defaultperformer)

## Storage

Development builds store their database, models, and command logs in the `Luma-Assistant` directory under the operating system's generic application-data directory. On macOS that is `~/Library/Application Support/Luma-Assistant`. Qt preferences have a separate application identity. Install any needed models through Model Setup for this application.

This does not guarantee that a developer cannot manually configure the same directories; keep the default settings when checking isolation.

## Local development files

Instructions for local coding assistants are not part of the distributed source. `AGENTS.md` and other local development instruction files are ignored. Before publication, inspect the tracked file list and complete a dependency, secret and personal-data audit.
