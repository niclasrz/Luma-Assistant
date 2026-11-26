"""Parse explicit schedule commands and review exact local changes."""

import re
import sqlite3
from collections.abc import Callable
from datetime import datetime, timedelta

from luma.automations import (
    AutomationError,
    AutomationStore,
    Step,
    Workflow,
    automation_path,
)
from luma.core.command import Intent
from luma.core.execution import ActionResult

Confirm = Callable[[str], bool]
_EXACT = {
    "show my scheduled tasks": "list",
    "show what luma executed today": "today",
    "disable all scheduled tasks": "disable",
    "cancel my reminder": "cancel_reminder",
}
_EXAMPLE = "Try ‘remind me tomorrow at 5 PM to review my documents’."


def parse_schedule(text: str) -> tuple[str, str] | None:
    text = re.sub(r"^(?:hey )?luma(?:,\s*|\s+)", "", text.strip(), flags=re.IGNORECASE).rstrip(" .!?")
    exact = _EXACT.get(text.casefold())
    if exact is not None:
        return exact, ""
    if text.casefold().startswith("remind me "):
        return "remind", text
    match = re.fullmatch(r"(inspect scheduled task|cancel scheduled task|cancel reminder) (.+)", text, flags=re.IGNORECASE)
    if match:
        return match[1].casefold(), match[2].strip()
    return None


def _local_stamp(value: int) -> str:
    return datetime.fromtimestamp(value).astimezone().strftime("%Y-%m-%d %H:%M %Z")


def _state(workflow: Workflow, now: int) -> str:
    if not workflow.grant:
        return "Disabled"
    if workflow.expires <= now:
        return "Expired"
    if workflow.next_run is None:
        return "No future run"
    return "Next run " + _local_stamp(workflow.next_run)


def _reminder(text: str, now: datetime) -> tuple[str, int]:
    match = re.fullmatch(
        r"remind me (today|tomorrow) at (\d{1,2})(?::([0-5][0-9]))? *(am|pm)? to (.+)", text, flags=re.IGNORECASE,
    )
    if not match:
        raise AutomationError(_EXAMPLE)
    day, raw_hour, minute, meridiem, message = match.groups()
    hour = int(raw_hour)
    if meridiem and not 1 <= hour <= 12 or not meridiem and hour > 23:
        raise AutomationError("Choose a valid local time. " + _EXAMPLE)
    if meridiem:
        hour = hour % 12 + (12 if meridiem.casefold() == "pm" else 0)
    date = now + timedelta(days=int(day.casefold() == "tomorrow"))
    due = date.replace(hour=hour, minute=int(minute or 0), second=0, microsecond=0)
    stamp = int(due.timestamp())
    if stamp <= now.timestamp() or datetime.fromtimestamp(stamp) != due or due.replace(fold=1).timestamp() != stamp:
        raise AutomationError("Choose a future local time outside a daylight-saving clock change.")
    if len(message.strip()) > 160 or not message.strip() or "\x00" in message:
        raise AutomationError("Use a reminder message with 1 to 160 characters.")
    return message.strip(), stamp


def _run(kind: str, target: str, confirm: Confirm | None) -> str:
    now = datetime.now()
    stamp = int(now.timestamp())
    path = automation_path()
    if kind == "remind":
        message, due = _reminder(target, now)
        if confirm is None:
            return "Type the reminder in the Assistant to review and confirm it."
        if not confirm(f"Show this reminder at {_local_stamp(due)}?\n\n{message}\n\nLuma must be open to show it."):
            return "Reminder discarded."
        AutomationStore(path).approve(message[:80], (Step(Intent.REMINDER, message),), due, 0, due + 86400, approved=True)
        return f"Reminder set for {_local_stamp(due)}."
    if not path.is_file():
        return "There are no saved scheduled tasks."
    store = AutomationStore(path)
    if kind == "today":
        midnight = int(now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
        activity = store.recent_activity(midnight)
        return "\n".join(f"{_local_stamp(run.started)} · {name} · {run.status}" for name, run in activity) or (
            "No scheduled tasks ran today."
        )
    workflows = store.workflows()
    if kind == "list":
        return "\n".join(f"{item.name} · {_state(item, stamp)}" for item in workflows) or "There are no saved scheduled tasks."
    if kind == "inspect scheduled task":
        matches = tuple(item for item in workflows if item.name.casefold() == target.casefold())
        if len(matches) != 1:
            return "Use ‘show my scheduled tasks’ to find a unique task name."
        item = matches[0]
        records = store.history(item.id)
        steps = "\n".join(f"{step.intent.value.replace('_', ' ').capitalize()} · {step.target}" for step in item.steps)
        latest = f"\n\nLast run · {records[0].status}\n{records[0].detail}" if records else "\n\nNo recorded execution."
        return f"{item.name}\n{_state(item, stamp)}\n{steps}{latest}"
    approved = tuple(item for item in workflows if item.grant and item.expires > stamp)
    if kind == "disable":
        selected = approved
    else:
        reminders_only = kind in {"cancel_reminder", "cancel reminder"}
        selected = tuple(item for item in approved if (
            (not reminders_only or any(step.intent is Intent.REMINDER for step in item.steps))
            and (not target or item.name.casefold() == target.casefold())
            and (kind != "cancel_reminder" or item.next_run is not None)
        ))
        if len(selected) > 1:
            return "More than one task matches. Use ‘show my scheduled tasks’ and enter its exact name."
    if not selected:
        return "No matching approved schedules."
    if confirm is None:
        return "Type this request in the Assistant to review and confirm the change."
    names = "\n".join(item.name for item in selected[:6])
    more = f"\n…and {len(selected) - 6} more" if len(selected) > 6 else ""
    if not confirm(f"Disable {len(selected)} scheduled task(s)?\n\n{names}{more}\n\nExecution history will be kept."):
        return "Schedules kept."
    store.revoke_reviewed(selected)
    return f"Disabled {len(selected)} scheduled task(s)."


def run_schedule(text: str, confirm: Confirm | None) -> ActionResult:
    request = parse_schedule(text)
    if request is None:
        return ActionResult("Unknown schedule command.", False, "invalid_schedule", log=False)
    try:
        result = _run(*request, confirm)
    except AutomationError as error:
        return ActionResult(str(error), False, "invalid_schedule", log=False)
    except (OSError, sqlite3.Error):
        return ActionResult("Could not read or save scheduled tasks. Check local storage and try again.", False, log=False)
    return ActionResult(result, True, log=False)
