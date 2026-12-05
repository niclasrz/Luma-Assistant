"""Live weather acceptance in the packaged app with isolated data.

Every Open-Meteo response the app receives is recorded, and each displayed value is
compared with that raw response. Native location is exercised only when the
configuration asks for it, because it can show the system permission prompt.
"""

import json
import re
import socket
import sys
import time
import traceback
from datetime import date, timedelta
from pathlib import Path
from typing import Any


def _round(value: float) -> str:
    whole = round(value)
    return f"−{abs(whole)}" if whole < 0 else str(whole)


def weather_smoke(config_file: str) -> None:
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication

    from luma import paths
    from luma.core.controller import process_command
    from luma.gui import window as desktop
    from luma.weather import locate
    from luma.weather.open_meteo import OpenMeteoProvider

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
    settings.sync()
    from luma.search.catalog import save_folders

    save_folders(paths.database_path(), [], mode="off")

    raw: list[tuple[str, dict]] = []
    original = OpenMeteoProvider._fetch

    failures: list[str] = []

    def recording(self, url):
        try:
            data = original(self, url)
        except Exception as error:
            failures.append(f"{url.split('?')[0]}: {error!r} caused by {error.__cause__!r}")
            print("provider failure:", failures[-1], file=sys.stderr, flush=True)
            raise
        raw.append((url, data))
        return data

    OpenMeteoProvider._fetch = recording
    results: dict[str, Any] = {"isolated_data": paths.database_path().is_relative_to(state)}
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

    def ask(text: str, timeout: float = 90.0) -> str:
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
        wait(lambda: chat.worker is None and not chat.busy, timeout)
        reply = replies[-1] if replies else chat.status.text()
        card = presented[-1][0] if presented else None
        conversation.append({
            "ask": text, "reply": reply, "seconds": round(time.monotonic() - began, 2),
            "card": None if card is None else {"title": card.title, "rows": list(card.rows)},
            "provider_urls": [url.split("?")[0] + "?" + "&".join(
                part for part in url.split("?", 1)[1].split("&") if part.split("=")[0] in (
                    "name", "language", "latitude", "longitude", "forecast_days", "timezone"))
                for url, _ in raw[start:]],
        })
        return reply

    def last_forecast() -> dict:
        return next(data for url, data in reversed(raw) if "api.open-meteo.com/v1/forecast" in url)

    def matches_provider(reply: str, day: date) -> bool:
        """The summary, precipitation and current lines equal the recorded provider values."""
        data = last_forecast()
        daily = data["daily"]
        index = daily["time"].index(day.isoformat())
        low, high = daily["temperature_2m_min"][index], daily["temperature_2m_max"][index]
        probability, amount = daily["precipitation_probability_max"][index], daily["precipitation_sum"][index]
        ok = f"{_round(low)} to {_round(high)} °C" in reply
        ok &= (f"{probability}% chance" in reply) if probability is not None else "probability not available" in reply or \
            "not available" in reply
        # Amounts below 0.1 mm are left out of the shorter answer.
        ok &= f"{amount:.1f} mm" in reply if amount is not None and amount >= 0.1 else True
        local_today = date.fromisoformat(data["current"]["time"][:10])
        if day == local_today:
            ok &= f"Now {_round(data['current']['temperature_2m'])} °C" in reply
        return ok

    def local_today() -> date:
        return date.fromisoformat(last_forecast()["current"]["time"][:10])

    try:
        reply = ask("What's the weather in Zurich?")
        checks["named_city_shared_name"] = reply.startswith("Zurich, Switzerland") and matches_provider(reply, local_today())
        checks["dynamic_island_card"] = bool(conversation[-1]["card"]) and conversation[-1]["card"]["title"] == (
            "Weather · Zurich, Switzerland")
        today = local_today()
        friday = today + timedelta(days=(4 - today.weekday()) % 7)
        reply = ask("What about Friday?")
        checks["follow_up_keeps_city"] = reply.startswith("Zurich, Switzerland") and matches_provider(reply, friday)
    except Exception:  # noqa: BLE001 - one failed live step must not hide the others
        for name in ['named_city_shared_name', 'dynamic_island_card', 'follow_up_keeps_city']:
            checks.setdefault(name, False)
        results.setdefault("step_errors", []).append(traceback.format_exc(limit=3))

    try:
        reply = ask("What's the weather tomorrow in Bali?")
        data = last_forecast()
        bali_tomorrow = date.fromisoformat(data["current"]["time"][:10]) + timedelta(days=1)
        checks["region_and_destination_timezone"] = (
            reply.startswith("Bali, Indonesia · island") and data["timezone"] == "Asia/Makassar"
            and f"Tomorrow, {bali_tomorrow:%a} {bali_tomorrow.day} {bali_tomorrow:%b}" in reply
            and matches_provider(reply, bali_tomorrow))
    except Exception:  # noqa: BLE001 - one failed live step must not hide the others
        for name in ['region_and_destination_timezone']:
            checks.setdefault(name, False)
        results.setdefault("step_errors", []).append(traceback.format_exc(limit=3))

    try:
        reply = ask("Wie wird das Wetter morgen in Zürich?")
        checks["german_named_city"] = reply.startswith("Zürich, Schweiz") and matches_provider(
            reply, local_today() + timedelta(days=1))
    except Exception:  # noqa: BLE001 - one failed live step must not hide the others
        for name in ['german_named_city']:
            checks.setdefault(name, False)
        results.setdefault("step_errors", []).append(traceback.format_exc(limit=3))

    try:
        reply = ask("Will it rain tomorrow in London?")
        daily = last_forecast()["daily"]
        tomorrow = local_today() + timedelta(days=1)
        chance = daily["precipitation_probability_max"][daily["time"].index(tomorrow.isoformat())]
        checks["rain_question"] = reply.startswith("London, United Kingdom") and (
            f"({chance}% chance" in reply if chance is not None else "no probability" in reply) and matches_provider(
                reply, tomorrow)
    except Exception:  # noqa: BLE001 - one failed live step must not hide the others
        for name in ['rain_question']:
            checks.setdefault(name, False)
        results.setdefault("step_errors", []).append(traceback.format_exc(limit=3))

    try:
        reply = ask("hourly forecast for tomorrow in Tokyo")
        hourly = last_forecast()["hourly"]
        target = (local_today() + timedelta(days=1)).isoformat() + "T12:00"
        noon = hourly["time"].index(target)
        checks["hourly"] = f"12:00 · {_round(hourly['temperature_2m'][noon])} °C" in reply
    except Exception:  # noqa: BLE001 - one failed live step must not hide the others
        for name in ['hourly']:
            checks.setdefault(name, False)
        results.setdefault("step_errors", []).append(traceback.format_exc(limit=3))

    try:
        ahead = date.today() + timedelta(days=5)
        reply = ask(f"Wetter am {ahead.day}.{ahead.month}. in Wien")
        checks["explicit_date"] = reply.startswith("Wien, Österreich") and matches_provider(reply, ahead)
    except Exception:  # noqa: BLE001 - one failed live step must not hide the others
        for name in ['explicit_date']:
            checks.setdefault(name, False)
        results.setdefault("step_errors", []).append(traceback.format_exc(limit=3))

    try:
        far = date.today() + timedelta(days=25)
        reply = ask(f"weather on {far:%B} {far.day} in Zurich")
        checks["outside_forecast_range"] = "is not available yet" in reply and "covers" in reply
    except Exception:  # noqa: BLE001 - one failed live step must not hide the others
        for name in ['outside_forecast_range']:
            checks.setdefault(name, False)
        results.setdefault("step_errors", []).append(traceback.format_exc(limit=3))

    try:
        reply = ask("What's the weather in Springfield?")
        checks["ambiguous_place_asks"] = reply.startswith("Several places are called Springfield")
    except Exception:  # noqa: BLE001 - one failed live step must not hide the others
        for name in ['ambiguous_place_asks']:
            checks.setdefault(name, False)
        results.setdefault("step_errors", []).append(traceback.format_exc(limit=3))

    try:
        voice = process_command("What's the weather tomorrow in Paris?", source="voice")
        results["voice_reply"] = voice
        checks["voice_source"] = voice.startswith("Paris, France") and matches_provider(voice, local_today() + timedelta(days=1))
    except Exception:  # noqa: BLE001 - one failed live step must not hide the others
        for name in ['voice_source']:
            checks.setdefault(name, False)
        results.setdefault("step_errors", []).append(traceback.format_exc(limit=3))

    try:
        real_lookup = socket.getaddrinfo
    except Exception:  # noqa: BLE001 - one failed live step must not hide the others
        for name in []:
            checks.setdefault(name, False)
        results.setdefault("step_errors", []).append(traceback.format_exc(limit=3))

    try:
        def offline(*args, **kwargs):
            raise socket.gaierror(8, "nodename nor servname provided, or not known")
    except Exception:  # noqa: BLE001 - one failed live step must not hide the others
        for name in []:
            checks.setdefault(name, False)
        results.setdefault("step_errors", []).append(traceback.format_exc(limit=3))

    try:
        socket.getaddrinfo = offline
        try:
            reply = ask("What's the weather in Paris?")
        finally:
            socket.getaddrinfo = real_lookup
        checks["offline_explained"] = "Weather needs an internet connection" in reply
    except Exception:  # noqa: BLE001 - one failed live step must not hide the others
        for name in ['offline_explained']:
            checks.setdefault(name, False)
        results.setdefault("step_errors", []).append(traceback.format_exc(limit=3))

    if config.get("native_location"):
        from importlib import import_module

        core_location = import_module("CoreLocation")
        results["location_services_enabled"] = bool(core_location.CLLocationManager.locationServicesEnabled())
        results["authorization_before"] = int(core_location.CLLocationManager.alloc().init().authorizationStatus())
        locate.forget()
        reply = ask("What's the weather?", timeout=120)
        results["authorization_after"] = int(core_location.CLLocationManager.alloc().init().authorizationStatus())
        results["native_location_reply"] = reply
        settings.setValue(locate.DEFAULT_PLACE_KEY, "Luzern, Schweiz")
        settings.sync()
        locate.forget()
        fallback = ask("Wie wird das Wetter morgen?", timeout=120)
        results["after_default_reply"] = fallback
        if re.match(r"(?:[^\n]+ · your location|Your location)\n", reply):
            checks["native_location_used"] = matches_provider(reply, local_today())
        else:
            checks["native_location_failure_explained"] = bool(re.search(
                r"isn't allowed|turned off|wasn't approved|couldn't be determined|isn't available", reply))
            checks["default_location_fallback"] = fallback.startswith("Luzern, Schweiz · your default location")
        # The user's own place is the device location when authorized, otherwise the default.
        own = (" · your location\n", "Your location\n", " · your default location\n")
        sequence = [
            ("What is the weather tomorrow?", own), ("What is the weather tomorrow in Zurich?", ("Zurich",)),
            ("What is the weather tomorrow in Bali?", ("Bali",)), ("And what about Friday?", ("Bali",)),
            ("What is the weather tomorrow?", own), ("Wie wird das Wetter morgen in Zürich?", ("Zürich",)),
            ("Regnet es morgen?", own), ("Wie warm wird es morgen?", own), ("What's the weather like outside?", own),
            # Typed quickly or transcribed from speech, without apostrophes.
            ("whats the weather tomorrow", own), ("hows the weather tomorrow", own),
            ("whats the weather in berlin", ("Berlin, Germany",)),
            ("whats the weather in pennsylvania tomorrow", ("Pennsylvania, United States",)),
            ("whats the weather tomorrow", own),
        ]
        answered = [(text, expected, ask(text, timeout=120)) for text, expected in sequence]
        results["location_sequence"] = [{"ask": text, "reply": reply} for text, _, reply in answered]
        checks["location_sequence_places"] = all(
            any(marker in reply for marker in expected) if expected is own else reply.startswith(expected)
            for _, expected, reply in answered)
        # Short answers: the place, the day's summary and a details line; the source is the citation.
        checks["location_sequence_complete"] = all(
            "°C" in reply and re.search(r"\d+% chance|chance not available", reply) and len(reply.splitlines()) <= 4
            for _, _, reply in answered)
        # Bali's Friday is "Tomorrow, Fri …" once it is past midnight there.
        checks["friday_follow_up_kept_bali"] = answered[3][2].startswith("Bali") and bool(
            re.search(r"\bFri(?:day)?\b", answered[3][2]))
        checks["named_place_kept_default"] = settings.value(locate.DEFAULT_PLACE_KEY) == "Luzern, Schweiz"
        checks["no_city_demanded"] = not any("name a city" in reply.casefold() for _, _, reply in answered)

    try:
        checks.update(_orb_reply_checks(app, window, center, conversation, results, wait))
    except Exception:  # noqa: BLE001 - one failed live step must not hide the others
        checks.setdefault("orb_reply_transparent", False)
        results.setdefault("step_errors", []).append(traceback.format_exc(limit=3))

    window._quit_luma()
    wait(lambda: window._shutdown_complete, 20)
    checks["gui_shutdown"] = window._shutdown_complete
    results["provider_failures"] = failures
    results["conversation"] = conversation
    results["checks"] = checks
    results["passed"] = all(checks.values())
    output.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    raise SystemExit(0 if results["passed"] else 1)


def _orb_reply_checks(app, window, center, conversation, results, wait) -> dict[str, bool]:
    """Present answers beneath the orb in the packaged app and inspect the native window.

    The reply window must be non-opaque with a clear background, and the pixels it draws
    must be glyphs and their outline only, for short, numeric, weather and long answers in
    both themes. The panel keeps its native material and the weather card stays structured.
    """
    from importlib import import_module

    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtGui import QImage

    material = center.material_backend
    weather = next((turn["reply"] for turn in conversation if turn["ask"].endswith("in Bali?")), "")
    answers = {
        "short": "Opened Converter.", "calculation": "Result: 26750", "weather": weather,
        "long": "Luma keeps long answers readable beneath the orb. " * 14,
    }
    center.hide()
    wait(lambda: not center.isVisible(), 5)
    try:
        objc = import_module("objc")
    except ImportError:
        objc = None
    seen: dict[str, Any] = {}
    transparent = complete = True
    for name, text in answers.items():
        for mode in ("Light", "Dark"):
            window.window_settings.settings.setValue("command_center_theme", mode)
            window._display_result(text)
            wait(lambda: window.reply.isVisible(), 5)
            reply = window.reply
            image = QImage(reply.size(), QImage.Format.Format_ARGB32_Premultiplied)
            image.fill(Qt.GlobalColor.transparent)
            reply.render(image, QPoint())
            alphas = [image.pixelColor(x, y).alpha() for y in range(image.height()) for x in range(image.width())]
            covered = sum(1 for alpha in alphas if alpha >= 128) / len(alphas)
            clear_rows = min(
                sum(1 for x in range(image.width()) if image.pixelColor(x, y).alpha() == 0) / image.width()
                for y in range(image.height())
            )
            native: dict[str, Any] = {}
            if objc is not None:
                view = objc.objc_object(c_void_p=int(reply.winId()))
                ns_window = view.window()
                native = {"opaque": bool(ns_window.isOpaque()),
                          "background_alpha": float(ns_window.backgroundColor().alphaComponent())}
            seen[f"{name}-{mode}"] = {
                "size": [reply.width(), reply.height()], "covered": round(covered, 3),
                "least_clear_row": round(clear_rows, 3), "shown": reply.text.text(),
                "details": reply.details.isVisible(), **native,
            }
            transparent &= covered < 0.6 and clear_rows > 0.08 and not native.get("opaque", True) and (
                native.get("background_alpha", 1.0) == 0.0)
            if name in ("short", "calculation", "weather"):
                complete &= not reply.details.isVisible() and reply.text.text() == (
                    "26,750" if name == "calculation" else text.strip())
            app.processEvents()
    window._dismiss_response()
    # Hiding the panel releases its backdrop by design; showing it again must restore the same material.
    window._show_command_center()
    wait(lambda: center.isVisible() and center.material_backend == material, 10)
    results["orb_reply"] = seen
    results["panel_material"] = {"before": material, "after": center.material_backend}
    weather_card = next((turn["card"] for turn in conversation if turn["ask"].endswith("in Bali?")), None)
    return {
        "orb_reply_transparent": transparent,
        "orb_reply_complete_weather": bool(weather) and complete,
        "orb_reply_long_offers_details": bool(seen["long-Dark"]["details"]),
        "panel_material_unchanged": material == center.material_backend,
        # A day other than today is one row: the day, the range, the rain chance and the source.
        "dynamic_island_weather_card": bool(weather_card) and weather_card["title"] == "Weather · Bali, Indonesia"
        and bool(weather_card["rows"]) and "°" in weather_card["rows"][0]
        and weather_card["rows"][-1].endswith("Open-Meteo"),
    }
