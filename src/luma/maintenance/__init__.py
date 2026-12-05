"""On-demand maintenance commands. Filesystem and provider adapters are lazy."""

from typing import Literal

Mode = Literal["updates", "large", "storage", "downloads", "duplicates", "preview"]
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


def mode_for(text: str) -> Mode | None:
    return COMMANDS.get(text.replace("’", "'"))
