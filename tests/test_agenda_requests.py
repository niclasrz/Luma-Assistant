from datetime import date, datetime, time

import pytest

from luma.agenda import request
from luma.agenda.request import EventDraft, MissingTime, parse_draft, parse_query

# Thursday 3 December 2026, 10:00 local time.
NOW = datetime(2026, 12, 3, 10, 0).astimezone()
THURSDAY, FRIDAY, MONDAY = date(2026, 12, 3), date(2026, 12, 4), date(2026, 12, 7)


@pytest.mark.parametrize(("text", "title", "start", "end"), [
    ("Add dentist tomorrow at 15:00", "Dentist", time(15), time(16)),
    ("Create a meeting with Alex on Friday at 10 for one hour", "Meeting with Alex", time(10), time(11)),
    ("Add gym tomorrow at 18:00", "Gym", time(18), time(19)),
    ("Block two hours tomorrow morning for studying", "Studying", time(9), time(11)),
    ("Trag morgen um 15 Uhr einen Zahnarzttermin ein", "Zahnarzttermin", time(15), time(16)),
])
def test_complete_bilingual_creation_drafts(text, title, start, end):
    draft = parse_draft(text, NOW, direct=True)
    assert isinstance(draft, EventDraft)
    assert (draft.title, draft.day, draft.start, draft.end) == (title, FRIDAY, start, end)


@pytest.mark.parametrize("text", [
    "Add lunch tomorrow around 12:00", "Add lunch tomorrow or Friday at 12:00",
    "Add lunch tomorrow at 12:00 or 13:00", "Add standup every Friday at 10:00",
    "Add a meeting tomorrow at 10:00 and invite Alex", "Add dentist tomorrow", "Add dentist at 15:00",
])
def test_uncertain_or_consequential_requests_need_review(text):
    assert parse_draft(text, NOW, direct=True) is None


def question(text: str) -> request.AgendaQuery:
    query = parse_query(text, NOW)
    assert query is not None
    return query


@pytest.mark.parametrize(("text", "kind", "first", "days"), [
    ("what's up today", "day", THURSDAY, 1),
    ("Whats up today?", "day", THURSDAY, 1),
    ("Hey Luma, what's up tomorrow?", "day", FRIDAY, 1),
    ("what do I have tomorrow", "day", FRIDAY, 1),
    ("what's on friday", "day", FRIDAY, 1),
    ("anything on tomorrow?", "day", FRIDAY, 1),
    ("what does my day look like", "day", THURSDAY, 1),
    ("show me my calendar", "day", THURSDAY, 1),
    ("show tomorrow's calendar", "day", FRIDAY, 1),
    ("do I have any meetings today", "day", THURSDAY, 1),
    ("what's on my plate today", "day", THURSDAY, 1),
    ("what do I have on the 12th", "day", date(2026, 12, 12), 1),
    ("how does my week look", "week", THURSDAY, 7),
    ("how busy am I this week", "week", THURSDAY, 7),
    ("what's on my calendar for next week", "week", MONDAY, 7),
    ("what's my schedule like this weekend", "week", date(2026, 12, 5), 2),
    ("what's next", "next", THURSDAY, 30),
    ("when is my next meeting", "next", THURSDAY, 30),
    ("was steht heute an", "day", THURSDAY, 1),
    ("Was steht heute in meinem Kalender?", "day", THURSDAY, 1),
    ("was habe ich morgen", "day", FRIDAY, 1),
    ("Welche Termine habe ich morgen?", "day", FRIDAY, 1),
    ("wie sieht meine woche aus", "week", THURSDAY, 7),
])
def test_calendar_questions(text, kind, first, days):
    query = parse_query(text, NOW)
    assert query is not None
    assert (query.kind, query.first, query.days) == (kind, first, days)


@pytest.mark.parametrize("text", [
    "organize my week", "plan my week", "help me plan my day", "give me an overview of my week", "plane meine woche",
])
def test_organizing_the_week_or_day_adds_notes(text):
    query = parse_query(text, NOW)
    assert query is not None and query.plan


@pytest.mark.parametrize(("text", "first", "start", "end"), [
    ("am I free tomorrow at 3pm", FRIDAY, time(15), time(16)),
    ("am I free on friday afternoon", FRIDAY, time(13), time(17)),
    ("am I busy on monday morning", MONDAY, time(9), time(12)),
    ("when am I free tomorrow", FRIDAY, None, None),
    ("habe ich morgen nachmittag zeit", FRIDAY, time(13), time(17)),
    ("bin ich am freitag um 15 uhr frei", FRIDAY, time(15), time(16)),
])
def test_free_time_questions(text, first, start, end):
    query = parse_query(text, NOW)
    assert query is not None
    assert (query.kind, query.first, query.start, query.end) == ("free", first, start, end)


@pytest.mark.parametrize("text", [
    "what's up", "what is today", "what's the weather tomorrow", "what's going on in the world today",
    "how do I share my calendar", "what's the best calendar app for my mac", "remind me tomorrow at 5 pm",
])
def test_other_requests_are_not_calendar_questions(text):
    assert parse_query(text, NOW) is None


@pytest.mark.parametrize(("text", "title", "day", "start", "end"), [
    ("add dentist tomorrow at 3pm", "Dentist", FRIDAY, time(15), time(16)),
    ("Add Dentist tomorrow at 3 PM.", "Dentist", FRIDAY, time(15), time(16)),
    ("schedule a meeting with Anna on Friday at 10 for an hour", "Meeting with Anna", FRIDAY, time(10), time(11)),
    ("put gym on my calendar monday at 6pm", "Gym", MONDAY, time(18), time(19)),
    ("add lunch with Max tomorrow from 12 to 1:30", "Lunch with Max", FRIDAY, time(12), time(13, 30)),
    ("create event team sync next tuesday 14:00-15:00", "Team sync", date(2026, 12, 8), time(14), time(15)),
    ("add call with Sarah at 4:30 for 30 minutes", "Call with Sarah", THURSDAY, time(16, 30), time(17)),
    ("book a call with the bank on 15.12. um 9", "Call with the bank", date(2026, 12, 15), time(9), time(10)),
    ("Luma, add check in at the hotel on friday at 3", "Check in at the hotel", FRIDAY, time(15), time(16)),
    ("plan dinner with Anna on friday at 7", "Dinner with Anna", FRIDAY, time(19), time(20)),
    ("add an appointment with the doctor next wednesday at 8:15", "Appointment with the doctor",
     date(2026, 12, 9), time(8, 15), time(9, 15)),
    ("add flight to Berlin on the 20th at 06:45", "Flight to Berlin", date(2026, 12, 20), time(6, 45), time(7, 45)),
    ("add yoga at 9", "Yoga", FRIDAY, time(9), time(10)),
    ("block focus time tomorrow morning", "Focus time", FRIDAY, time(9), time(12)),
    ("schedule a 1:1 with Tom tomorrow at noon", "1:1 with Tom", FRIDAY, time(12), time(13)),
    ("trag Zahnarzt morgen um 15 Uhr ein", "Zahnarzt", FRIDAY, time(15), time(16)),
    ("füge morgen um 10 Uhr Meeting mit Anna hinzu", "Meeting mit Anna", FRIDAY, time(10), time(11)),
    ("erstelle einen Termin Zahnarzt am Freitag um 15 Uhr", "Zahnarzt", FRIDAY, time(15), time(16)),
    ("neuer Termin morgen 9 Uhr Standup", "Standup", FRIDAY, time(9), time(10)),
])
def test_new_events(text, title, day, start, end):
    draft = parse_draft(text, NOW)
    assert isinstance(draft, EventDraft)
    assert (draft.title, draft.day, draft.start, draft.end) == (title, day, start, end)


def test_a_date_without_a_time_is_an_all_day_event():
    draft = parse_draft("add mom's birthday on december 12", NOW)
    assert isinstance(draft, EventDraft)
    assert (draft.title, draft.day, draft.all_day) == ("Mom's birthday", date(2026, 12, 12), True)
    begin, finish = draft.moments()
    assert (begin.date(), finish.date()) == (date(2026, 12, 12), date(2026, 12, 13))


def test_repeating_events():
    weekly = parse_draft("add team standup every monday at 9", NOW)
    daily = parse_draft("add gym every day at 7am", NOW)
    assert isinstance(weekly, EventDraft) and (weekly.day, weekly.repeat) == (MONDAY, "WEEKLY")
    assert isinstance(daily, EventDraft) and (daily.start, daily.repeat) == (time(7), "DAILY")


@pytest.mark.parametrize("text", ["add an event called dentist", "schedule dentist", "add dentist to my calendar"])
def test_an_event_without_a_time_asks_when(text):
    assert parse_draft(text, NOW) == MissingTime("Dentist")


@pytest.mark.parametrize("text", [
    "add dentist", "add 5 and 3", "add files to the converter", "remind me tomorrow at 5 pm to call mom",
    "plan my week", "organize my day",
])
def test_other_requests_are_not_new_events(text):
    assert parse_draft(text, NOW) is None


def test_a_reply_with_only_the_time_completes_the_event():
    missing = MissingTime("Dentist")
    draft = request.complete(missing, "tomorrow at 3", NOW)
    assert draft is not None and (draft.title, draft.day, draft.start) == ("Dentist", FRIDAY, time(15))
    assert request.complete(missing, "what's the weather tomorrow", NOW) is None


def test_the_pending_title_expires(monkeypatch):
    monkeypatch.setattr(request.clock, "monotonic", lambda: 1000.0)
    request.remember_missing(MissingTime("Dentist"))
    assert request.awaiting() == MissingTime("Dentist")
    monkeypatch.setattr(request.clock, "monotonic", lambda: 1000.0 + request._PENDING_SECONDS + 1)
    assert request.awaiting() is None
    request.forget_missing()


def test_drafts_survive_the_trip_to_the_window():
    draft = EventDraft("Zahnarzt", FRIDAY, time(15), time(16), "WEEKLY", True)
    assert EventDraft.from_json(draft.to_json()) == draft
    with pytest.raises((ValueError, TypeError)):
        EventDraft.from_json('{"title": "", "day": "2026-12-04"}')


def test_follow_ups_continue_the_last_calendar_question(monkeypatch):
    monkeypatch.setattr(request.clock, "monotonic", lambda: 500.0)
    request.remember_query(question("what's up today"))
    tomorrow = request.follow_up("and tomorrow?", NOW)
    week = request.follow_up("und nächste Woche?", NOW)
    assert tomorrow is not None and (tomorrow.kind, tomorrow.first) == ("day", FRIDAY)
    assert week is not None and (week.kind, week.first, week.german) == ("week", MONDAY, True)
    assert request.follow_up("and in Bern?", NOW) is None
    request.remember_query(question("am I free today at 3pm"))
    friday = request.follow_up("what about friday?", NOW)
    assert friday is not None and (friday.kind, friday.first, friday.start) == ("free", FRIDAY, time(15))
    monkeypatch.setattr(request.clock, "monotonic", lambda: 500.0 + request._PENDING_SECONDS + 1)
    assert request.follow_up("and tomorrow?", NOW) is None


def test_a_follow_up_goes_to_whichever_answered_last(monkeypatch):
    from luma.core.command import Intent
    from luma.nlu import router

    monkeypatch.setattr(request.clock, "monotonic", lambda: 500.0)
    request.remember_query(question("what's up today"))
    monkeypatch.setattr(router.weather_context, "answered_at", lambda: 400.0)
    assert router.route_command("and tomorrow?").intent is Intent.AGENDA
    monkeypatch.setattr(router.weather_context, "answered_at", lambda: 600.0)
    assert router.route_command("and tomorrow?").intent is not Intent.AGENDA
