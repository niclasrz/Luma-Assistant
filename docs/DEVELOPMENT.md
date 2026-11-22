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

The Windows GitHub Actions workflow packages a development preview and performs an offscreen GUI startup smoke test. A successful CI run does not prove audio devices, permissions, or model downloads work on a particular computer.

## Storage

Development builds use a distinct `Luma-Assistant` directory under the operating system's generic application-data directory. They use separate Qt settings and do not automatically import V1 data. The desktop application identity is different from that of the original Luma installation.

This does not guarantee that a developer cannot manually configure the same directories; keep the default settings when checking isolation.

## Local development files

Instructions for local coding assistants are not part of the distributed source. `AGENTS.md` and other local development instruction files are ignored. Before publication, inspect the tracked file list and complete a dependency, secret and personal-data audit.
