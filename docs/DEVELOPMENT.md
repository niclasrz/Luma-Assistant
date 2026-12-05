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

## Command entry

Use the existing Assistant input or voice for utility commands. Under **Settings → Appearance**, **Open Luma globally** registers only the chosen chord. A conflict leaves the previous chord working. The application menu remains an alternative when global registration is unavailable.

## Selected text

Say **Summarize this selected paragraph** while the source app is focused. Luma checks the same app and OS permissions as the selected-text shortcut, then summarizes on-device. Typing that command opens the selected-text panel and prepares the action for the next shortcut press within 60 seconds. A pasted paragraph requires **Run on-device**.

Open **Selected Text** from the Luma or orb menu to paste a passage or enable its global shortcut. Choose an available shortcut and approve each supported source app before capture. macOS also needs the Accessibility grant for the Luma process. Capture is limited to supported focused text controls in TextEdit, Safari and Chrome on macOS, or Notepad, Edge and Chrome installed in standard system locations on Windows. Unsupported controls can use manual paste. Protected fields are blocked.

Selection actions use the configured on-device model. Capture and results stay in the compact panel until dismissal or expiry. **Copy result** writes to the clipboard only when selected. The source app handles any subsequent edit.

## Clipboard history

Open **Settings → Privacy → Clipboard history** for privacy onboarding. Once enabled, use **Resume** to allow imports and **Pause** to stop them. Say or type **Search clipboard for …**, **Pause clipboard history**, or **Resume clipboard history**. Search, delete individual entries and clear all from the compact panel. Capture starts paused after every restart. Closing the panel also pauses capture.

On macOS, use **Import clipboard** and review the item before saving it. The system pasteboard does not reliably identify the original application. Luma excludes known bundle IDs when a source hint or foreground application identifies one. On Windows, manual import also works. You can additionally choose approved executables for a visible recording session. Luma accepts automatic copies only when it can match the clipboard owner to the approved foreground app. Sessions end after 15 minutes, on panel dismissal, or on detected lock, session switch or suspend. If Windows cannot start a recording session, manual import remains available.

Known password managers, privacy markers and detectable secure input block capture. Unmarked secrets, relayed copies and secure controls that the OS does not expose can evade those signals. Only save material you intend to keep. Luma leaves the system clipboard and OS clipboard history settings alone.

History expires after 1, 7 or 30 days and holds at most 100 items or 32 MiB of encrypted payloads. Identical items move to the top and retain their original expiration. SQLite stores encrypted payloads using a key held in the local macOS Keychain or Windows Credential Manager. Search runs locally over recent text and links. Luma does not synchronize, transmit or include history in its conversation exports. OS backups or filesystem snapshots may retain copies after deletion.

## Screen understanding

Open **Screen Understanding** from the orb menu, or say **Extract the text from this screenshot**, **Summarize the text in this selected area**, or **Explain what's on my screen**. Choose a native screen source, open a screenshot, or explicitly paste an image. The native picker authorizes one window or display for one frame. Drag across the frozen preview to crop, or focus it and use the arrow keys to trim, Shift and arrows to move, and Home to reset. The crop follows the frame's pixels on the chosen display, including Retina and mixed-DPI setups. One selection covers one source.

Choose English, German, or both. macOS uses Apple Vision. Windows uses local Tesseract with English and German language files. Install Tesseract into the standard `Program Files\Tesseract-OCR` directory with `eng.traineddata` and `deu.traineddata` in `tessdata`. For a Windows source run, also build the picker DLL with `cmake -S native/windows -B build/native -A x64` and `cmake --build build/native --config Release`. Windows preview builds include the picker DLL. If screen access is denied or unavailable, open or paste an image.

**Copy text** writes the extracted text to the clipboard. **Save text** exports it to the chosen file. Summarization uses the configured local text model and labels its result as based on extracted text. For local visual analysis, use a source install with `python -m pip install -e ".[local-vision]"`, then choose an installed LLaVA 1.5 GGUF and its matching projector under **Local vision setup**. The default packages omit that optional runtime and model weights.

The source frame stays in memory during cropping. Luma releases it when processing begins and clears the crop and results on cancellation, panel dismissal or expiry. Inactive previews and results expire after 60 seconds. Luma keeps them out of conversation history and memory. OS-protected content can appear blank or be refused, and ordinary visible pixels can still contain sensitive material. Review the crop before sharing it.

## Window management

Use the Assistant input or voice to launch, focus, snap, center, transfer or arrange supported applications. Try **Launch Brave**, **Focus VS Code**, **Snap Brave right**, **Center Firefox**, **Move Firefox to monitor 2**, or **Put VS Code on the left and Brave on the right**. The app catalog covers VS Code, Brave, Chrome, Edge, Firefox and the platform's built-in Safari, TextEdit or Notepad where installed in recognized locations. **My browser** resolves only when a single supported browser has an eligible window.

Geometry commands use the selected window's current display work area. A two-app arrangement uses the first window's display. Monitor 1 is the primary display, with other displays ordered by desktop position. Transfers preserve native size when it fits and keep the window inside the target work area. Fullscreen, maximized, minimized, hidden, protected or ambiguous targets are declined for geometry changes. Focus remains subject to the operating system's rules.

macOS window control requires explicitly granted Accessibility permission. Luma limits geometry to eligible windows it can match on the current visible desktop, without switching Spaces. Windows window geometry uses physical coordinates under per-monitor DPI awareness and honors native foreground restrictions. **Restore previous layout** undoes one successful change for the current session. Luma declines restoration if the displays, target identity or window position have changed.

## Diagnostics and Keep Awake

Use voice or the Assistant input to ask **What's using the most RAM?**, **Why is my Mac running slowly?**, **What's draining my battery?**, or **How much free storage do I have?** The slow-computer question also accepts **my computer** or **my PC**. Luma samples only when asked. The process scan is capped at 512 entries and reports unavailable or incomplete data. CPU and network rates use a short sample. Resident memory can include shared pages, and available RAM is a capacity indicator. Free storage refers to the volume containing your home directory.

Battery results report only values the OS supplies. macOS health and cycle information is shown when the system inventory provides it. Per-process CPU activity can suggest possible contributors to battery drain. Exact per-process energy use is unavailable. Luma uses no account or elevated privileges for these commands.

Say **Keep the computer awake for two hours** to start a timed idle-sleep request or **Stop keeping my computer awake** to release it. Choose a duration from 1 minute to 24 hours. A small status next to the orb shows the requested end time. The display can still sleep, and OS policies, lid closure or manual sleep can take precedence. Windows Modern Standby can end requests earlier on battery power. Luma releases its request on stop, expiry and exit.

## Safe maintenance

Use the Assistant input or voice to check for app updates, find large files, see what’s taking up storage space, clean up Downloads, find duplicate files, or show what would be deleted. Each opens a temporary review in the compact panel. **Check now** queries Homebrew’s official formula and cask records or Microsoft’s default WinGet catalog through the installed, system-wide Microsoft-signed desktop PowerShell provider. Homebrew uses its current metadata with automatic updates disabled. Unsupported or ambiguous sources are surfaced as unavailable. Luma does discovery only.

Choose a specific local folder inside your home directory for each review. File-index grants neither authorize maintenance changes nor change during maintenance. Inspection is top-level, capped at 1,000 entries and approximately two seconds. Duplicate detection also caps content hashing at 256 MiB and approximately five seconds. It compares file sizes and SHA-256, and each group must retain at least one verified unchanged copy. File totals describe the scanned scope. They do not predict reclaimed space.

Select individual files, preview exact source and destination names, then approve the move. Each batch covers up to 50 files and stops before its next move on cancellation. Downloads groups items into Images, Documents, Archives, Videos, Audio and Other. Cleanup moves selected files to a recovery folder on the same volume and immediately frees zero bytes. **Review undo** shows the latest restorable batch in a folder you approve again. **Open recovery folder** lets you review staged items in Finder or Explorer and use the system Trash or Recycle Bin yourself. Luma writes its execution journal locally. Undo also protects any file that now occupies the original name.

Luma excludes protected, hidden, incomplete, hard-linked and symlinked files and known cloud-backed locations, placeholders or reparse points. Other fully local sync providers can be indistinguishable from ordinary folders. Recent writes and files locked by applications that enforce locking can also block moves. The preview shows exact names and stale entries are skipped.

## Optional status overlay

Open **Settings → Dynamic Island** to set the island preferences. The Dynamic Island is enabled by default. You can independently show Luma task activity, Now Playing, the overlay on displays without a notch, and playback controls. The Windows Preferences pane labels it **Status overlay**. The pause delay controls how long a paused session remains visible. The island follows the orb's display. It yields to active Luma operations and confirmation prompts and returns after their results. **Preview answers from public sources** is a separate opt-in. Full answers and sources remain in Luma.

- **macOS Spotify desktop**. Turn on **Connect Spotify desktop** while Spotify is running and approve macOS Automation when prompted. Luma reads Spotify's AppleScript playback properties and uses the documented player commands. The integration uses a music icon for artwork.
- **Windows native sessions**. Luma uses Windows Global System Media Transport Controls for Spotify and compatible browser sessions. Windows controls which fields and buttons a session exposes and typically identifies browser sessions by application. A browser identified by Windows may be able to play different services without exposing which site supplied the session.
- **Browser extension**. Turn on **Browser playback** and copy the pairing code. In Brave, Chrome or Edge, open the extensions page, enable **Developer mode** and choose **Load unpacked**. Select `browser/now-playing` from this repository, open the extension's options and pair using the code. Start playback in a regular YouTube, YouTube Music or Spotify Web tab. A playing tab may need to be reloaded if it was open during extension setup. The extension uses only the media fields accessible on those sites. It excludes private windows and protected media it can detect. Safari and Firefox do not support this extension.

The extension sends only the current session to a token-protected loopback endpoint. Luma neither requests remote artwork nor keeps listening history. The overlay can pause, resume and seek where supported, and displays next and previous buttons only when available. It preserves keyboard focus. The Luma menu provides keyboard-accessible playback buttons when the provider supports them. macOS suppresses the overlay over fullscreen windows and on Space changes, and Windows consults native fullscreen and presentation state.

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

## Quitting and long sessions

**Quit Luma** cancels running work, releases the microphone, global shortcuts, Keep Awake and the status overlay, and closes the panel. Closing the panel with **Done** or Escape only dismisses it. Quitting normally completes within a second. A native call that cannot observe cancellation, such as OCR, a scan of a stalled network volume or audio-device start-up, can delay it. After six seconds Luma saves its settings, logs which tasks were still stopping and ends the process.

Microphone capture uses PortAudio callback streams with bounded waits. If the input device stops delivering audio, for example after sleep or when a headset disconnects, a recording reports the stalled microphone. Wake-word listening restarts after a growing pause of up to one minute. Luma reloads the audio device list before the next recording.

## Interaction feedback

In the Luma panel, open **Settings → Sounds** to adjust interaction sounds, preview the volume, or turn on **Quiet mode**. Startup, shutdown, responses and finished jobs have short tones. Playback uses the system audio output and skips regular cues during command capture.

Wake and listening tones are a separate option because the microphone can pick up speaker audio. Optional trackpad feedback on macOS uses the system performer and depends on the input device. [Qt sound effects](https://doc.qt.io/qt-6/qsoundeffect.html) [AppKit haptic feedback](https://developer.apple.com/documentation/appkit/nshapticfeedbackmanager/defaultperformer)

## Storage

Development builds store their database, models, and command logs in the `Luma-Assistant` directory under the operating system's generic application-data directory. On macOS that is `~/Library/Application Support/Luma-Assistant`. Qt preferences have a separate application identity. Install any needed models through Model Setup for this application.

This does not guarantee that a developer cannot manually configure the same directories; keep the default settings when checking isolation.

## Local development files

Instructions for local coding assistants are not part of the distributed source. `AGENTS.md` and other local development instruction files are ignored. Before publication, inspect the tracked file list and complete a dependency, secret and personal-data audit.
