# Luma Assistant

**A local-first desktop assistant for macOS and Windows.**

Luma combines direct commands, speech recognition, local AI, file search, and a lightweight desktop interface. This repository is the next stage of development: an extensible personal assistant with a command center, conversations, desktop actions, automations, and optional online integrations.

> **Development status:** Work in progress. This repository is private during development. No public release is available yet.

## Direction

The application should remain useful without an internet connection. Local AI and deterministic commands answer requests on the device. Online lookup and integrations are optional, with clear permissions. Automations will run only within explicitly approved scopes.

## Current foundation

The project builds on an existing Python application with a Qt-based orb, command routing, a local file index, voice transcription, wake-word support, a calculator, weather requests, and logging. The compact command center adds local conversations, opt-in sourced lookup, local file conversion, and Google Calendar. Voice responses appear as text, with optional notification tones. The Assistant also accepts local reminder and schedule commands. [Conversations and model setup](docs/CONVERSATIONS.md) · [Converter](docs/CONVERTER.md) · [Calendar](docs/CALENDAR.md) · [Local workflows](docs/AUTOMATIONS.md)

For the development sequence, see [Roadmap](docs/ROADMAP.md). The original project remains separate; see [Source baseline](docs/SOURCE_BASELINE.md).

## Development setup

Python 3.12 or newer is required. Installation and platform-specific instructions will be validated as the new application identity and packaging are established.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
python -m pytest -q
```

On Windows, activate the environment with `.venv\Scripts\activate` instead.

### Windows local AI setup

Local AI on Windows requires the optional CPU inference runtime. From the activated development environment, install it with `python -m pip install -e ".[dev,windows-ai]"`. If pip builds the runtime from source, use the Windows build tools specified by the upstream package. Then install a GGUF profile from **Model Setup**. The unsigned Windows CI preview covers core desktop features and leaves the optional local inference runtime out of the bundle. [Runtime installation requirements](https://github.com/abetlen/llama-cpp-python#installation)

## Development

Luma is an independently developed and maintained project.

AI-assisted development tools may be used for code review, debugging, and architectural decisions.

AI-assisted tools have also contributed to implementation, tests, and documentation. The imported code and its source history are documented in [Source baseline](docs/SOURCE_BASELINE.md).

## Licence

A public-source licence will be chosen after reviewing the included code, assets, and third-party dependencies. Until then, the repository remains private.
