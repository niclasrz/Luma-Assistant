"""Live market quote acceptance in the packaged app with isolated data.

Twelve Data's public demo key covers AAPL only. With LUMA_TWELVE_DATA_KEY set in the
environment, the run also checks TSLA, NVDA and the S&P 500. The key is never written
to disk or to the report. Each displayed value is compared with the recorded response.
"""

import json
import os
import socket
import sys
import time
import traceback
from pathlib import Path
from typing import Any


def quotes_smoke(config_file: str) -> None:
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication

    from luma import paths
    from luma.core import controller
    from luma.gui import window as desktop
    from luma.markets import twelve_data
    from luma.search.catalog import save_folders

    config = json.loads(Path(config_file).read_text(encoding="utf-8"))
    state, output = Path(config["state"]), Path(config["output"])
    app = QApplication([])
    app.setApplicationName(paths.APPLICATION_NAME)
    state.mkdir(parents=True, exist_ok=True)
    paths.QStandardPaths.writableLocation = lambda _location: str(state)
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(state))
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.SystemScope, str(state / "system"))
    settings = paths.application_settings()
    settings.setValue("feedback/sounds", False)
    settings.setValue("online_knowledge_enabled", True)
    settings.sync()
    save_folders(paths.database_path(), [], mode="off")

    personal = os.environ.get("LUMA_TWELVE_DATA_KEY", "").strip()
    key_holder = {"key": personal or "demo"}
    # The credential vault is replaced for this isolated run only.
    controller.market_key = lambda: key_holder["key"]
    raw: list[tuple[str, dict[str, Any]]] = []
    original = twelve_data.TwelveData._get

    def recording(self, path, params):
        try:
            data = original(self, path, params)
        except Exception as error:
            print(f"provider {path} {params.get('symbol')}: {error!r}", file=sys.stderr, flush=True)
            raise
        raw.append((f"{path}:{params.get('symbol')}", data))
        return data

    twelve_data.TwelveData._get = recording
    results: dict[str, Any] = {"isolated_data": paths.database_path().is_relative_to(state),
                               "personal_key": bool(personal)}
    checks: dict[str, bool] = {}
    conversation: list[dict[str, Any]] = []

    def wait(condition, timeout: float = 60.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            app.processEvents()
            if condition():
                return True
            time.sleep(0.02)
        return bool(condition())

    window = desktop.LumaWindow()
    window.show()
    window._show_command_center()
    center = window._command_center
    if center is None:
        raise RuntimeError("Could not open the packaged command center")
    chat = center.chat
    presented: list[tuple[Any, str]] = []
    chat.result_presented.connect(lambda card, text: presented.append((card, text)))

    def ask(text: str) -> str:
        start = len(raw)
        presented.clear()
        replies: list[str] = []
        chat.question.setText(text)
        began = time.monotonic()
        chat.send_button.click()
        worker = chat.worker
        if worker is not None:
            worker.answer_ready.connect(replies.append)
            worker.failed.connect(replies.append)
        wait(lambda: chat.worker is None and not chat.busy)
        reply = replies[-1] if replies else chat.status.text()
        print(f"asked {text!r} in {time.monotonic() - began:.1f}s: {reply[:80]!r}", file=sys.stderr, flush=True)
        card = presented[-1][0] if presented else None
        conversation.append({
            "ask": text, "reply": reply, "seconds": round(time.monotonic() - began, 2),
            "card": None if card is None else {"title": card.title, "rows": list(card.rows)},
            "provider_calls": [name for name, _ in raw[start:]],
        })
        return reply

    def matches(reply: str, symbol: str) -> bool:
        data = next(data for name, data in reversed(raw) if name == f"quote:{symbol}")
        price, change, percent = float(data["close"]), float(data["change"]), float(data["percent_change"])
        ok = f"{price:,.2f}" in reply and f"{abs(change):,.2f}" in reply and f"({percent:+.2f}%)" in reply
        return ok and ("Market open" in reply) == bool(data.get("is_market_open"))

    def step(names: list[str], action) -> None:
        try:
            action()
        except Exception:  # noqa: BLE001 - one failed live step must not hide the others
            for name in names:
                checks.setdefault(name, False)
            results.setdefault("step_errors", []).append(traceback.format_exc(limit=3))

    def apple() -> None:
        reply = ask("What's Apple's stock price?")
        checks["aapl_matches_provider"] = reply.startswith("Apple Inc. (AAPL · NASDAQ)") and matches(reply, "AAPL")
        card = conversation[-1]["card"]
        checks["aapl_dynamic_island_card"] = bool(card) and card["title"] == "AAPL · NASDAQ"
        reply = ask("Was kostet eine Apple-Aktie?")
        checks["german_apple"] = matches(reply, "AAPL")

    step(["aapl_matches_provider", "aapl_dynamic_island_card", "german_apple"], apple)

    def others() -> None:
        if personal:
            for text, symbol in (("What are Tesla stocks?", "TSLA"), ("How much is TSLA trading at?", "TSLA"),
                                 ("How much is Nvidia up today?", "NVDA"), ("Wie steht die Tesla-Aktie?", "TSLA")):
                reply = ask(text)
                checks[f"live: {text}"] = matches(reply, symbol)
            reply = ask("What's the S&P 500 at?")
            index = any(name == "quote:SPX" for name, _ in raw)
            checks["live: S&P 500"] = (index and matches(reply, "SPX")) or (
                "its price is not the index level" in reply and matches(reply, "SPY"))
        else:
            reply = ask("What are Tesla stocks?")
            checks["demo_key_limit_explained"] = "demo key only covers" in reply
            reply = ask("What's the S&P 500 at?")
            checks["demo_key_index_explained"] = "demo key only covers" in reply

    step(["others"], others)

    def preferences() -> None:
        settings.setValue("online_knowledge_enabled", False)
        before = len(raw)
        reply = ask("Wie steht die Tesla-Aktie?")
        checks["online_lookup_off"] = "Turn on Online lookup" in reply and len(raw) == before
        settings.setValue("online_knowledge_enabled", True)
        key_holder["key"] = ""
        reply = ask("What's Apple's stock price?")
        checks["missing_key"] = "need your own free Twelve Data API key" in reply
        key_holder["key"] = personal or "demo"
        real_lookup = socket.getaddrinfo

        def offline(*args, **kwargs):
            raise socket.gaierror(8, "nodename nor servname provided, or not known")

        socket.getaddrinfo = offline
        try:
            reply = ask("What's Apple's stock price?")
        finally:
            socket.getaddrinfo = real_lookup
        checks["offline_explained"] = "need an internet connection" in reply

    step(["online_lookup_off", "missing_key", "offline_explained"], preferences)

    def voice() -> None:
        reply = controller.process_command("What's Apple's stock price?", source="voice")
        results["voice_reply"] = reply
        checks["voice_source"] = matches(reply, "AAPL")

    step(["voice_source"], voice)

    window._quit_luma()
    wait(lambda: window._shutdown_complete, 20)
    checks["gui_shutdown"] = window._shutdown_complete
    results["raw_quotes"] = [{"call": name, **{field: data.get(field) for field in (
        "symbol", "name", "exchange", "currency", "close", "previous_close", "change", "percent_change",
        "is_market_open", "datetime", "last_quote_at")}} for name, data in raw if name.startswith("quote:")]
    results["conversation"] = conversation
    results["checks"] = checks
    results["passed"] = all(checks.values())
    output.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    raise SystemExit(0 if results["passed"] else 1)
