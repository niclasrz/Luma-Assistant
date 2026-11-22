import json
from pathlib import Path


def calculate_metrics(log_path: Path) -> dict:
    """Read a JSONL command log and summarize performance metrics."""

    if not log_path.is_file():
        return _empty_metrics()

    entries = []

    with log_path.open("r", encoding="utf-8") as file:
        for line in file:
            line = line.strip()

            if not line:
                continue

            try:
                entry = json.loads(line)

                if isinstance(entry, dict):
                    entries.append(entry)

            except json.JSONDecodeError:
                continue

    return _aggregate(entries)


def _empty_metrics() -> dict:
    return {
        "total": 0,
        "successful": 0,
        "failed": 0,
        "success_rate": 0.0,
        "average_duration_ms": 0.0,
        "errors": {},
        "by_source": {},
        "ai_fallbacks": 0,
        "ai_fallback_rate": 0.0,
        "successful_ai_fallbacks": 0,
        "failed_ai_fallbacks": 0,
        "ai_success_rate": 0.0,
        "ai_errors": 0,
    }


def _aggregate(entries: list[dict]) -> dict:
    total = len(entries)

    successful = sum(
        1
        for entry in entries
        if entry.get("success")
    )

    failed = total - successful

    success_rate = (
        successful / total * 100
        if total
        else 0.0
    )

    durations = [
        entry["duration_ms"]
        for entry in entries
        if "duration_ms" in entry
    ]

    average_duration_ms = (
        sum(durations) / len(durations)
        if durations
        else 0.0
    )

    errors: dict[str, int] = {}

    for entry in entries:
        error = entry.get("error")

        if error:
            errors[error] = errors.get(error, 0) + 1

    # Group statistics by input source.
    grouped: dict[str, list[dict]] = {}

    for entry in entries:
        source = entry.get("source", "text")

        grouped.setdefault(
            source,
            [],
        ).append(entry)

    by_source = {
        source: _source_summary(items)
        for source, items in grouped.items()
    }

    # Optional language-model fallback metrics.
    ai_entries = [
        entry
        for entry in entries
        if entry.get("ai_used", False)
    ]

    ai_fallbacks = len(ai_entries)

    ai_fallback_rate = (
        ai_fallbacks / total * 100
        if total
        else 0.0
    )

    successful_ai_fallbacks = sum(
        1
        for entry in ai_entries
        if entry.get("success")
    )

    failed_ai_fallbacks = (
        ai_fallbacks - successful_ai_fallbacks
    )

    ai_success_rate = (
        successful_ai_fallbacks / ai_fallbacks * 100
        if ai_fallbacks
        else 0.0
    )

    ai_errors = sum(
        1
        for entry in ai_entries
        if entry.get("ai_error")
    )

    return {
        "total": total,
        "successful": successful,
        "failed": failed,
        "success_rate": round(
            success_rate,
            1,
        ),
        "average_duration_ms": round(
            average_duration_ms,
            2,
        ),
        "errors": errors,
        "by_source": by_source,
        "ai_fallbacks": ai_fallbacks,
        "ai_fallback_rate": round(
            ai_fallback_rate,
            1,
        ),
        "successful_ai_fallbacks": successful_ai_fallbacks,
        "failed_ai_fallbacks": failed_ai_fallbacks,
        "ai_success_rate": round(
            ai_success_rate,
            1,
        ),
        "ai_errors": ai_errors,
    }


def _source_summary(
    entries: list[dict],
) -> dict:
    total = len(entries)

    successful = sum(
        1
        for entry in entries
        if entry.get("success")
    )

    rate = (
        successful / total * 100
        if total
        else 0.0
    )

    return {
        "total": total,
        "successful": successful,
        "failed": total - successful,
        "success_rate": round(
            rate,
            1,
        ),
    }


if __name__ == "__main__":
    from luma.services.logger import log_path

    print(
        json.dumps(
            calculate_metrics(log_path()),
            indent=2,
            ensure_ascii=False,
        )
    )
