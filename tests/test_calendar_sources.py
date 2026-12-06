import json
from datetime import date, datetime, time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest

from luma.agenda import sources
from luma.agenda.request import EventDraft
from luma.core import controller
from luma.core.command import Intent
from luma.integrations import mac_calendar
from luma.integrations.google_calendar import Calendar, CalendarError, Event
from luma.integrations.mac_calendar import AccessDenied, MacCalendar
from luma.nlu.router import route_command


class NSDate:
    def __init__(self, seconds: float) -> None:
        self.seconds = seconds

    def timeIntervalSince1970(self) -> float:
        return self.seconds


def ns(moment: datetime) -> NSDate:
    return NSDate(moment.timestamp())


class FakeCalendar:
    def __init__(self, identifier: str, title: str, account: str, writable: bool = True) -> None:
        self.identifier, self.name, self.account, self.writable = identifier, title, account, writable

    def calendarIdentifier(self):
        return self.identifier

    def title(self):
        return self.name

    def source(self):
        return SimpleNamespace(title=lambda: self.account)

    def allowsContentModifications(self):
        return self.writable


class FakeEvent:
    def __init__(self, store, title="", start=None, end=None, all_day=False, calendar=None, status=0) -> None:
        self.store, self._title, self._start, self._end = store, title, start, end
        self._all_day, self._calendar, self._status = all_day, calendar, status
        self.identifier = ""
        self.rules: list[object] = []

    def title(self):
        return self._title

    def startDate(self):
        return self._start

    def endDate(self):
        return self._end

    def isAllDay(self):
        return self._all_day

    def calendar(self):
        return self._calendar

    def status(self):
        return self._status

    def eventIdentifier(self):
        return self.identifier

    def hasRecurrenceRules(self):
        return bool(self.rules)

    def setTitle_(self, value):
        self._title = value

    def setCalendar_(self, value):
        self._calendar = value

    def setAllDay_(self, value):
        self._all_day = value

    def setStartDate_(self, value):
        self._start = value

    def setEndDate_(self, value):
        self._end = value

    def addRecurrenceRule_(self, rule):
        self.rules.append(rule)


class FakeStore:
    def __init__(self, kit) -> None:
        self.kit = kit
        self.work = FakeCalendar("work", "Work", "me@gmail.com")
        self.home = FakeCalendar("home", "Home", "iCloud")
        self.events: list[FakeEvent] = []
        self.saved: list[FakeEvent] = []
        self.removed: list[tuple[FakeEvent, int]] = []

    def requestFullAccessToEventsWithCompletion_(self, handler):
        self.kit.status = 3 if self.kit.grant else 2
        handler(self.kit.grant, None)

    def calendarsForEntityType_(self, _kind):
        return [self.work, self.home]

    def refreshSourcesIfNecessary(self):
        return None

    def defaultCalendarForNewEvents(self):
        return self.work

    def predicateForEventsWithStartDate_endDate_calendars_(self, start, end, calendars):
        return start.seconds, end.seconds, calendars

    def eventsMatchingPredicate_(self, predicate):
        start, end, calendars = predicate
        return [item for item in self.events if item._start is not None and item._end is not None
                and item._start.seconds < end and item._end.seconds > start
                and (calendars is None or item._calendar in calendars)]

    def saveEvent_span_commit_error_(self, event, _span, _commit, _error):
        event.identifier = f"event-{len(self.saved) + 1}"
        self.saved.append(event)
        return True, None

    def eventWithIdentifier_(self, identifier):
        return next((item for item in self.saved if item.identifier == identifier), None)

    def removeEvent_span_commit_error_(self, event, span, _commit, _error):
        self.removed.append((event, span))
        return True, None


class FakeKit:
    EKEntityTypeEvent = 0
    EKSpanThisEvent, EKSpanFutureEvents = 0, 1
    EKRecurrenceFrequencyDaily, EKRecurrenceFrequencyWeekly = 0, 1

    def __init__(self, status: int = 3, grant: bool = True) -> None:
        self.status, self.grant = status, grant
        kit = self

        class Store:
            @staticmethod
            def authorizationStatusForEntityType_(_kind):
                return kit.status

            @staticmethod
            def alloc():
                return SimpleNamespace(init=lambda: kit.store)

        class Events:
            @staticmethod
            def eventWithEventStore_(store):
                return FakeEvent(store)

        class Rule:
            @staticmethod
            def alloc():
                return SimpleNamespace(initRecurrenceWithFrequency_interval_end_=lambda frequency, *_: ("rule", frequency))

        self.EKEventStore, self.EKEvent, self.EKRecurrenceRule = Store, Events, Rule
        self.store = FakeStore(self)


@pytest.fixture
def kit(monkeypatch):
    fake = FakeKit()
    monkeypatch.setattr(mac_calendar, "_kit", lambda: fake)
    monkeypatch.setattr(mac_calendar, "_ns_date", ns)
    return fake


def local(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute).astimezone()


def test_mac_calendar_reads_every_calendar_and_turns_all_day_events_into_days(kit):
    store = kit.store
    store.events = [
        FakeEvent(store, "Standup", ns(local(3, 9)), ns(local(3, 9, 30)), calendar=store.work),
        FakeEvent(store, "Birthday", ns(local(3, 0)), ns(local(3, 23, 59) .replace(second=59)), True, store.home),
        FakeEvent(store, "Cancelled", ns(local(3, 11)), ns(local(3, 12)), calendar=store.work, status=3),
    ]
    events = MacCalendar().events(mac_calendar.CALENDAR_ID_ALL, local(3, 0), local(4, 0))
    assert [event.title for event in events] == ["Birthday", "Standup"]
    birthday = events[0]
    assert (birthday.start, birthday.end) == (date(2026, 12, 3), date(2026, 12, 4))
    names = [calendar.name for calendar in MacCalendar().calendars()]
    assert names == ["All calendars", "Work · me@gmail.com", "Home · iCloud"]


def test_mac_calendar_asks_for_access_once_and_reports_a_refusal(kit):
    kit.status, kit.grant = 0, True
    MacCalendar().request_access()
    assert kit.status == 3
    kit.status = 2
    with pytest.raises(AccessDenied, match="Privacy & Security › Calendars"):
        MacCalendar().events(mac_calendar.CALENDAR_ID_ALL, local(3, 0), local(4, 0))


def test_mac_calendar_adds_to_the_default_calendar_and_undo_removes_the_series(kit):
    calendar = MacCalendar()
    added = calendar.add("Standup", local(7, 9), local(7, 10), all_day=False, repeat="WEEKLY")
    saved = kit.store.saved[0]
    assert (added.identifier, added.calendar, added.repeating) == ("event-1", "Work · me@gmail.com", True)
    assert saved._calendar is kit.store.work and saved.rules == [("rule", 1)]
    calendar.remove(added)
    assert kit.store.removed == [(saved, kit.EKSpanFutureEvents)]


def test_an_all_day_event_ends_on_its_own_day_in_calendar(kit):
    MacCalendar().add("Birthday", local(12, 0), local(13, 0), all_day=True)
    saved = kit.store.saved[0]
    assert saved._all_day
    assert datetime.fromtimestamp(saved._end.seconds).astimezone() == local(12, 23, 59).replace(second=59)


def settings_for(kind):
    values = {sources.CONNECTED_KEY: kind is not None, sources.SOURCE_KEY: kind or ""}
    return SimpleNamespace(value=lambda key, default=None, type=None: values.get(key, default),
                           setValue=values.__setitem__)


def test_connection_state():
    assert sources.connected(settings_for(None)) is None
    assert sources.connected(settings_for("mac")) == "mac"
    assert sources.connected(settings_for("ical")) == "ical"


def test_nothing_connected_explains_how_to_connect(monkeypatch):
    monkeypatch.setattr(sources, "connected", lambda settings=None: None)
    monkeypatch.setattr(mac_calendar, "available", lambda: True)
    with pytest.raises(sources.NotConnected, match="Use this Mac's Calendar"):
        sources.read(local(3, 0), local(4, 0))


def test_a_read_only_connection_adds_events_through_google_calendar_in_the_browser():
    assert sources.target(kind="ical") == sources.Target("browser", "Google Calendar")
    draft = EventDraft("Dentist & check-up", date(2026, 12, 4), time(15), time(16), "WEEKLY")
    page = urlparse(sources.new_event_page(draft))
    query = parse_qs(page.query)
    assert (page.netloc, page.path) == ("calendar.google.com", "/calendar/render")
    assert query["action"] == ["TEMPLATE"] and query["text"] == ["Dentist & check-up"]
    begin = local(4, 15).astimezone(sources.UTC).strftime("%Y%m%dT%H%M%SZ")
    assert query["dates"][0].startswith(begin + "/")
    assert query["recur"] == ["RRULE:FREQ=WEEKLY"]
    all_day = parse_qs(urlparse(sources.new_event_page(EventDraft("Birthday", date(2026, 12, 12)))).query)
    assert all_day["dates"] == ["20261212/20261213"]


class FakeGoogle:
    can_write = True

    def __init__(self) -> None:
        self.account_id = "me@gmail.com"
        self.applied = []

    def calendars(self, _stop=None):
        return (Calendar("me@gmail.com", "Me", "Europe/Zurich", True, True),
                Calendar("holidays", "Holidays", "Europe/Zurich", False, False, selected=False))

    def events(self, calendar_id, start, end, query="", *, stop=None):
        return (Event("1", calendar_id, f"From {calendar_id}", start, end, "", False, False),)

    def apply(self, change, *, approved, stop=None):
        self.applied.append((change, approved))
        return {"id": change.idempotency_id, "etag": '"1"'}


def test_google_reads_only_the_calendars_shown_in_google_calendar(monkeypatch):
    google = FakeGoogle()
    monkeypatch.setattr(sources, "_google", lambda: google)
    events = sources.read(local(3, 0), local(4, 0), kind="google")
    assert [event.title for event in events] == ["From me@gmail.com"]


def test_google_adds_all_day_events_and_undo_deletes_them(monkeypatch):
    google = FakeGoogle()
    monkeypatch.setattr(sources, "_google", lambda: google)
    saved = sources.add(EventDraft("Birthday", date(2026, 12, 12)), kind="google")
    change, approved = google.applied[0]
    assert approved and change.times.payload() == {"start": {"date": "2026-12-12"}, "end": {"date": "2026-12-13"}}
    assert (saved.identifier, saved.etag) == (change.idempotency_id, '"1"')
    sources.undo(saved, "Birthday")
    delete, _approved = google.applied[1]
    assert delete.action == "delete" and delete.event.id == saved.identifier and delete.event.etag == '"1"'


def test_a_read_only_connection_refuses_to_add_directly():
    with pytest.raises(CalendarError):
        sources.add(EventDraft("Dentist", date(2026, 12, 4), time(15)), kind="ical")


# Controller --------------------------------------------------------------------------------

@pytest.fixture
def quiet(monkeypatch):
    monkeypatch.setattr(controller, "log_command", lambda **kwargs: None)


def test_asking_about_today_answers_from_the_calendar(monkeypatch, quiet):
    asked = []

    def events(start, end, stop):
        asked.append((start, end))
        return (Event("1", "primary", "Standup", start.replace(hour=9), start.replace(hour=9, minute=30), "", False, False),)

    monkeypatch.setattr(controller, "calendar_events", events)
    cards = []
    reply = controller.process_command("what's up today", on_card=cards.append)
    assert "09:00–09:30 Standup" in reply
    start, end = asked[0]
    assert start.time() == time(0) and (end - start).days == 8
    assert cards and cards[0].title.startswith("Today, ")


def test_asking_without_a_calendar_opens_the_connection(monkeypatch, quiet):
    def events(*_args):
        raise sources.NotConnected("Connect your calendar first.")

    monkeypatch.setattr(controller, "calendar_events", events)
    tools, outcomes = [], []
    reply = controller.process_command("what do I have tomorrow", on_tool_opened=tools.append, on_outcome=outcomes.append)
    assert reply == "Connect your calendar first."
    assert tools == ["calendar-connect"] and outcomes == [False]


def test_a_new_event_is_only_proposed(monkeypatch, quiet):
    monkeypatch.setattr(controller, "calendar_target", lambda stop: sources.Target("mac", "Work"))
    tools = []
    reply = controller.process_command("add dentist tomorrow at 3pm", on_tool_opened=tools.append)
    assert reply.startswith("Add “Dentist” on ") and reply.endswith("· 15:00–16:00 to Work?")
    assert len(tools) == 1 and tools[0].startswith("calendar-add:")
    proposal = json.loads(tools[0].removeprefix("calendar-add:"))
    assert proposal["target"] == {"kind": "mac", "name": "Work"}
    assert proposal["draft"]["title"] == "Dentist" and proposal["draft"]["start"] == "15:00"


def test_luma_asks_when_and_the_next_reply_completes_the_event(monkeypatch, quiet):
    monkeypatch.setattr(controller, "calendar_target", lambda stop: sources.Target("mac", "Work"))
    tools = []
    try:
        assert controller.process_command("add an event called dentist", on_tool_opened=tools.append) == (
            "What date should I schedule it?")
        assert route_command("tomorrow at 3").intent is Intent.CLARIFY
        reply = controller.process_command("tomorrow at 3", on_tool_opened=tools.append)
        assert reply == "How long should the event last?"
        reply = controller.process_command("30 minutes", on_tool_opened=tools.append)
        assert reply.startswith("Add “Dentist” on ")
        assert tools[0].startswith("clarification:")
        assert tools[1].startswith("clarification:")
        assert tools[2].startswith("clarification-clear:")
        assert tools[3].startswith("calendar-add:")
        assert route_command("30 minutes").intent is not Intent.CLARIFY
    finally:
        controller.clarifications.clear()


def test_the_model_cannot_add_events():
    from luma.ai.interpreter import CommandInterpreter

    interpreter = CommandInterpreter.__new__(CommandInterpreter)
    command = interpreter._parse_response(json.dumps({"intent": "add_event", "target": "dentist"}))
    assert command.intent is Intent.UNKNOWN
