import json
from datetime import datetime
from pathlib import Path

from luma.paths import data_directory


def log_path() -> Path:
    return data_directory() / "logs" / "commands.jsonl"


def log_command(
    input_text: str,
    intent: str,
    target: str | None,
    success: bool,
    duration_ms: float,
    error: str | None = None,
    source: str = "text",
    ai_used: bool = False,
    ai_error: str | None = None,
) -> None:
    """Append one JSON line for each executed command."""

    path = log_path()
    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    entry = {
        "timestamp": datetime.now().isoformat(
            timespec="seconds"
        ),
        "source": source,
        "input_text": input_text,
        "intent": intent,
        "target": target,
        "success": success,
        "duration_ms": duration_ms,
        "error": error,
        "ai_used": ai_used,
        "ai_error": ai_error,
    }

    with path.open(
        "a",
        encoding="utf-8",
    ) as file:
        file.write(
            json.dumps(
                entry,
                ensure_ascii=False,
            )
            + "\n"
        )
