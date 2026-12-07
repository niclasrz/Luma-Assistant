import multiprocessing
import os
import platform
import sys

if __name__ == "__main__":
    if platform.system() == "Windows" and getattr(sys, "frozen", False):
        # The portable build ships the standard x64 PortAudio library.
        os.environ.pop("SD_ENABLE_ASIO", None)
    # Windowed Windows builds provide no console, but native model dependencies write to it.
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115 - standard stream lives until process exit.
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115 - standard stream lives until process exit.
    multiprocessing.freeze_support()
    if len(sys.argv) == 3 and sys.argv[1] == "--release-smoke":
        from smoke import smoke
        smoke(sys.argv[2])
    elif len(sys.argv) == 3 and sys.argv[1] == "--desktop-smoke":
        try:
            from desktop_smoke import desktop_smoke

            desktop_smoke(sys.argv[2])
        except Exception:  # noqa: BLE001 - Windowed builds report failures without a modal traceback.
            import json
            import traceback
            from pathlib import Path

            report = {"desktop_smoke_exception": traceback.format_exc()}
            Path(sys.argv[2]).write_text(json.dumps(report, indent=2), encoding="utf-8")
            raise SystemExit(1) from None
    elif len(sys.argv) == 3 and sys.argv[1] == "--v2-smoke":
        from v2_smoke import v2_smoke

        v2_smoke(sys.argv[2])
    elif len(sys.argv) == 3 and sys.argv[1] == "--files-smoke":
        from files_smoke import files_smoke
        files_smoke(sys.argv[2])
    elif len(sys.argv) == 3 and sys.argv[1] == "--weather-smoke":
        from weather_smoke import weather_smoke
        weather_smoke(sys.argv[2])
    elif len(sys.argv) == 3 and sys.argv[1] == "--quotes-smoke":
        from quotes_smoke import quotes_smoke
        quotes_smoke(sys.argv[2])
    elif len(sys.argv) == 3 and sys.argv[1] == "--voice-replay-smoke" and sys.platform == "darwin":
        from voice_replay import voice_replay
        voice_replay(sys.argv[2])
    elif len(sys.argv) == 3 and sys.argv[1] == "--release-inference":
        from inference import inference
        inference(sys.argv[2])
    elif len(sys.argv) == 3 and sys.argv[1] == "--windows-inference" and platform.system() == "Windows":
        from inference import windows_inference
        windows_inference(sys.argv[2])
    else:
        from luma.gui.window import main
        main()
