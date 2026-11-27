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

GitHub Actions checks dependencies, Ruff, Pyright, and the test suite on Apple Silicon macOS and Windows x64. Both jobs run the packaged desktop smoke test with their native Qt plugin and capture the panel. Windows also tests the separately installed HEIF codec. PySide6 6.11.2 is pinned because the Windows GUI suite aborted with 6.12.0. Physical microphone, permission, and model checks are tracked in [release readiness](RELEASE_READINESS.md).

## Extending actions

Register typed actions with `ActionRegistry` and a `Capability` description. Registrations and the caller's `allowed_intents` jointly constrain dispatch. Interactive commands and automations supply their own handlers so that automation grants and interactive callbacks keep their existing lifetimes. The AI validator has its own proposal allowlist.

For native permissions, implement `Permission.status()` and `Permission.request()` in the owning platform module. The packaged macOS microphone adapter uses `request_if_needed()` to preserve the immediate decision or asynchronous callback. Keep platform imports at the point of use, as the transcription, wake word, location and backdrop adapters do.

New command log records include intent, outcome, timing and error codes. Raw input, targets and inference exception details are omitted by default. Existing log records are retained.

## Selected text

Open **Selected Text** from the Luma or orb menu to paste a passage or enable its global shortcut. Choose an available shortcut and approve each supported source app before capture. macOS also needs the Accessibility grant for the Luma process. Capture is limited to supported focused text controls in TextEdit, Safari and Chrome on macOS, or Notepad, Edge and Chrome installed in standard system locations on Windows. Unsupported controls can use manual paste. Protected fields are blocked.

Selection actions use the configured on-device model. Capture and results stay in the compact panel until dismissal or expiry. **Copy result** writes to the clipboard only when selected. The source app handles any subsequent edit.

## Clipboard history

Open **Settings → Privacy → Clipboard history** for privacy onboarding. Once enabled, use **Resume** to allow imports and **Pause** to stop them. Say or type **Search clipboard for …**, **Pause clipboard history**, or **Resume clipboard history**. Search, delete individual entries and clear all from the compact panel. Capture starts paused after every restart. Closing the panel also pauses capture.

On macOS, use **Import clipboard** and review the item before saving it. The system pasteboard does not reliably identify the original application. Luma excludes known bundle IDs when a source hint or foreground application identifies one. On Windows, manual import also works. You can additionally choose approved executables for a visible recording session. Luma accepts automatic copies only when it can match the clipboard owner to the approved foreground app. Sessions end after 15 minutes, on panel dismissal, or on detected lock, session switch or suspend. If Windows cannot start a recording session, manual import remains available.

Known password managers, privacy markers and detectable secure input block capture. Unmarked secrets, relayed copies and secure controls that the OS does not expose can evade those signals. Only save material you intend to keep. Luma leaves the system clipboard and OS clipboard history settings alone.

History expires after 1, 7 or 30 days and holds at most 100 items or 32 MiB of encrypted payloads. Identical items move to the top and retain their original expiration. SQLite stores encrypted payloads using a key held in the local macOS Keychain or Windows Credential Manager. Search runs locally over recent text and links. Luma does not synchronize, transmit or include history in its conversation exports. OS backups or filesystem snapshots may retain copies after deletion.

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

In the Luma panel, open **Settings → Sounds** to adjust interaction sounds, preview the volume, or turn on **Quiet mode**. Startup, shutdown, responses and finished jobs have short tones. Playback uses the system audio output and skips regular cues during command capture.

Wake and listening tones are a separate option because the microphone can pick up speaker audio. Optional trackpad feedback on macOS uses the system performer and depends on the input device. [Qt sound effects](https://doc.qt.io/qt-6/qsoundeffect.html) [AppKit haptic feedback](https://developer.apple.com/documentation/appkit/nshapticfeedbackmanager/defaultperformer)

## Storage

Development builds store their database, models, and command logs in the `Luma-Assistant` directory under the operating system's generic application-data directory. On macOS that is `~/Library/Application Support/Luma-Assistant`. Qt preferences have a separate application identity. Install any needed models through Model Setup for this application.

This does not guarantee that a developer cannot manually configure the same directories; keep the default settings when checking isolation.

## Local development files

Instructions for local coding assistants are not part of the distributed source. `AGENTS.md` and other local development instruction files are ignored. Before publication, inspect the tracked file list and complete a dependency, secret and personal-data audit.
