import multiprocessing
import sys

if __name__ == "__main__":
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
    elif len(sys.argv) == 3 and sys.argv[1] == "--release-inference":
        from inference import inference
        inference(sys.argv[2])
    else:
        from luma.gui.window import main
        main()
