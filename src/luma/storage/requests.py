"""Local storage commands and review-only clarifications."""

import re
from decimal import Decimal

from luma.core.clarification import Choice, PendingRequest, Resolution, normalize
from luma.core.command import Command, Intent

REQUESTS = {
    "all": (
        "why is my storage full", "why is my disk full", "what is taking up so much space",
        "what's taking up so much space", "open storage", "show storage", "open storage manager",
        "warum ist mein speicher voll", "warum ist meine festplatte voll", "was belegt so viel speicher",
        "was nimmt so viel platz ein", "was verbraucht so viel speicherplatz", "öffne die speicherverwaltung",
    ),
    "system": ("show me what's inside system data", "show me what is inside system data", "show system data",
               "what's in system data", "zeige mir die systemdaten", "zeig mir die systemdaten",
               "was steckt in den systemdaten", "was ist in den systemdaten"),
    "largest": ("find my largest files", "show my largest files", "show me my largest files",
                "finde meine grössten dateien", "zeig mir meine grössten dateien", "zeige mir die grössten dateien"),
    "models": ("show me unused ai models", "show unused ai models", "show me unused models",
               "zeige mir ungenutzte ki modelle", "zeig mir ungenutzte ki modelle", "zeige mir unbenutzte ki modelle"),
    "installers": ("find old installers", "show me old installers", "finde alte installer",
                   "finde alte installationsdateien", "zeige mir alte installationsprogramme"),
    "cleanup": ("how much space could i recover", "how much space can i free up",
                "wie viel speicherplatz kann ich freigeben", "wie viel platz kann ich freigeben"),
    "ask": ("help me clean up my mac", "clean up my mac", "help me clean up my pc", "clean up my pc",
            "free up space", "clean up storage", "help me free up space", "clean up my computer"),
    "fragen": ("hilf mir meinen mac aufzuräumen", "hilf mir meinen pc aufzuräumen", "räume meinen mac auf",
               "räume meinen pc auf", "speicher freigeben", "speicherplatz freigeben"),
}


def storage_request(text: str) -> str | None:
    text = re.sub(r"(?<!\d),|[-’]", lambda m: "'" if m[0] == "’" else " ", text.casefold())
    text = " ".join(text.split()).removeprefix("please ").removeprefix("bitte ")
    for key, phrases in REQUESTS.items():
        if text in phrases:
            return "storage:" + key
    match = re.fullmatch(
        r"(?:(?:show(?: me)?|find|zeig[e]?(?: mir)?|finde) )?(?:all |alle )?"
        r"(?:files (?:larger than|over|bigger than)|dateien (?:grösser als|über)) "
        r"(\d{1,5}(?:[.,]\d{1,3})?|two|zwei) ?(kb|mb|gb|tb|gigabytes?)", text)
    if match:
        number = Decimal("2" if match[1] in ("two", "zwei") else match[1].replace(",", "."))
        return f"storage:over:{int(number * 1000 ** ('kmgt'.index(match[2][0])+1))}"
    return None


def storage_question(original: str, german: bool) -> PendingRequest:
    choices = (("Kandidaten", "cleanup"), ("Größte Dateien", "largest")) if german else (
        ("Safe to review", "cleanup"), ("Largest files", "largest"))
    aliases = {"cleanup": "cleanup", "safe to review": "cleanup", "kandidaten": "cleanup", "largest": "largest",
               "largest files": "largest", "grösste dateien": "largest"}

    return PendingRequest(
        Intent.MAINTENANCE, original, "storage", "scope",
        "Was möchtest du prüfen?" if german else "Which files would you like to review?",
        lambda answer: aliases.get(normalize(answer)),
        lambda key: Resolution(Intent.MAINTENANCE, Command(Intent.MAINTENANCE, f"storage:{key}")),
        tuple(Choice(label, key) for label, key in choices),
    )
