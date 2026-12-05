"""On-demand maintenance commands. Filesystem and provider adapters are lazy."""

import re
from typing import Literal

Mode = Literal["updates", "large", "storage", "downloads", "desktop", "duplicates", "preview"]
COMMANDS: dict[str, Mode] = {
    "check for app updates": "updates",
    "check app updates": "updates",
    "find large files on my computer": "large",
    "find large files": "large",
    "what's taking up storage space": "storage",
    "what is taking up storage space": "storage",
    "whats taking up storage space": "storage",
    "clean up my downloads folder": "downloads",
    "organize downloads": "downloads",
    "organize my downloads": "downloads",
    "organize my downloads folder": "downloads",
    "organize the downloads folder": "downloads",
    "clean up downloads": "downloads",
    "tidy up my downloads folder": "downloads",
    "räume meinen downloads-ordner auf": "downloads",
    "räume meinen downloads ordner auf": "downloads",
    "organisiere meine downloads": "downloads",
    "find duplicate files": "duplicates",
    "show what would be deleted": "preview",
}


class MaintenanceError(RuntimeError):
    """A safe, user-facing maintenance error."""


# "Organize my desktop", "Can you clean up the desktop for me?", "Räume meinen Schreibtisch auf".
_DESKTOP = re.compile(
    r"(?:(?:can|could|would)\s+you\s+|please\s+|bitte\s+)?"
    r"(?:organi[sz]e|clean\s+up|tidy(?:\s+up)?|sort|declutter|aufräumen|räume?|organisiere|sortiere)\s+"
    r"(?:(?:my|the|meinen|meine|den)\s+)?(?:desktop|schreibtisch)"
    r"(?:\s+(?:up|auf|for\s+me|please|bitte))*"
    r"|(?:desktop|schreibtisch)\s+(?:aufräumen|organisieren)"
)


def mode_for(text: str) -> Mode | None:
    text = " ".join(text.replace("’", "'").casefold().strip(" .!?").split())
    if _DESKTOP.fullmatch(text):
        return "desktop"
    return COMMANDS.get(text)
