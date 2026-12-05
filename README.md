# Luma Assistant

Luma is a local-first desktop assistant for typed and spoken commands, on-device chat, file search and conversion. The compact command center also supports reminders, calendar access and optional web, weather and market-data requests.

## Downloads

Check the [official download page](https://luma.sortexnetwork.com/) for the current release and platform availability. Luma 0.1.0 is in development. Public packages require platform verification, signing where applicable, and distribution clearance.

- **macOS:** Apple silicon and macOS 26.2 or later. For an approved DMG, open it and drag Luma Assistant to Applications.
- **Windows:** The preview targets x64 as a portable ZIP. Extract the complete ZIP and keep `LumaAssistant.exe` together with its companion files. A minimum Windows version has yet to be verified on physical hardware.

Allow microphone access to use voice input. Install a speech, wake-word or chat model from **Model Setup** when you need that feature. Local chat on Windows also needs a compatible inference runtime.

## Privacy

Speech recognition, local chat, file indexing and conversion run on your device. Luma saves preferences and conversations locally and searches folders you authorize. Model acquisition and optional weather, market data, online lookup and Google Calendar use their respective network services. Luma stores provider credentials in the operating system’s credential vault. See the [privacy page](https://luma.sortexnetwork.com/privacy.html).

## Development

Use Python 3.12. From a virtual environment, install the development dependencies and run the checks.

```sh
python -m pip install -e '.[dev]'
python -m pytest -q
python -m ruff check .
python -m pyright
```

The [development guide](docs/DEVELOPMENT.md) describes native setup and packaging. [Chat and models](docs/CONVERSATIONS.md), [Converter](docs/CONVERTER.md), [Calendar](docs/CALENDAR.md) and [Local workflows](docs/AUTOMATIONS.md) describe individual features. See [release readiness](docs/RELEASE_READINESS.md) for the signing, service and platform checks that govern distribution.

## Source and licensing

The [source baseline](docs/SOURCE_BASELINE.md) records the original project and imported material. The application’s public source license is pending confirmation of redistribution rights. Third-party components and downloaded models have their own terms. Geist is distributed with its [SIL Open Font License](src/luma/assets/geist/OFL.txt).
