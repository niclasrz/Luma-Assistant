from datetime import date, datetime, timedelta

from luma.agenda import compose
from luma.agenda.request import EventDraft, parse_query
from luma.integrations.google_calendar import Event

NOW = datetime(2026, 12, 3, 10, 0).astimezone()


def at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute).astimezone()


def event(title: str, start, end) -> Event:
    return Event(title.lower(), "primary", title, start, end, "", False, False)


TODAY = [
    event("Standup", at(3, 9), at(3, 9, 30)),
    event("Lunch with Anna", at(3, 12), at(3, 13)),
    event("Gym", at(3, 18), at(3, 19)),
    event("Mum's birthday", date(2026, 12, 3), date(2026, 12, 4)),
]


def answer(text: str, events, now: datetime = NOW) -> compose.Answer:
    query = parse_query(text, now)
    assert query is not None
    return compose.answer(query, events, now)


def test_today_lists_events_and_what_is_next():
    result = answer("what's up today", TODAY)
    lines = result.text.splitlines()
    assert lines[0] == "Today, Thu 3 Dec · 4 events"
    assert lines[1:5] == [
        "All day · Mum's birthday", "09:00–09:30 Standup", "12:00–13:00 Lunch with Anna", "18:00–19:00 Gym",
    ]
    assert lines[5] == "Next: Lunch with Anna at 12:00 (in 2 h)"
    assert result.card.title == "Today, Thu 3 Dec · 4 events"
    assert len(result.card.rows) == 3


def test_an_event_under_way_is_named_first():
    result = answer("what's up today", TODAY, now=at(3, 12, 15))
    assert result.text.splitlines()[-1] == "Now: Lunch with Anna until 13:00, then Gym at 18:00"


def test_an_empty_day_says_what_comes_next():
    later = [event("Dentist", at(7, 15), at(7, 16))]
    result = answer("what do I have tomorrow", later)
    assert result.text.splitlines() == ["Tomorrow, Fri 4 Dec · nothing planned", "Next: Dentist, Mon 7 Dec at 15:00"]


def test_german_answers():
    result = answer("was steht heute an", TODAY)
    assert result.text.splitlines()[0] == "Heute, 3. Dez · 4 Termine"
    assert "Ganztägig · Mum's birthday" in result.text


def test_the_week_has_one_line_per_day():
    week = TODAY + [
        event("Review", at(7, 9), at(7, 10)), event("Planning", at(7, 10), at(7, 11)),
        event("Workshop", at(7, 11), at(7, 13)), event("1:1", at(7, 14), at(7, 15)),
    ]
    result = answer("how does my week look", week)
    lines = result.text.splitlines()
    assert lines[0] == "Your week · 8 events"
    assert len(lines) == 8
    assert lines[2] == "Fri 4 · free"
    assert lines[5] == "Mon 7 · 4 events, 09:00–15:00"


def test_organizing_the_week_finds_overlaps_long_stretches_and_focus_time():
    week = [
        event("Design review", at(7, 14), at(7, 15)), event("Call with Max", at(7, 14, 30), at(7, 15, 30)),
        event("Review", at(8, 9), at(8, 10)), event("Planning", at(8, 10), at(8, 11)),
        event("Workshop", at(8, 11), at(8, 13)),
    ]
    result = answer("organize my week", week)
    assert "Overlap: Mon 7 Dec 14:30 · Design review and Call with Max" in result.text
    assert "No break: Tue 8 Dec 09:00–13:00" in result.text
    assert "Busiest: Tue 8 Dec · 3 events, 4 h" in result.text
    assert "Free for focus: Thu 09:00–18:00, Fri 09:00–18:00" in result.text
    assert result.text.splitlines()[-1] == "Say “block focus time Thursday morning” to reserve it."


def test_free_at_a_given_time():
    free = answer("am I free today at 3pm", TODAY)
    busy = answer("am I free today at 12:30", TODAY)
    assert free.text.splitlines()[0] == "Yes, you're free today 15:00–16:00."
    assert busy.text == "No, today 12:30–13:30 you have Lunch with Anna (12:00–13:00)."


def test_free_time_in_a_part_of_the_day():
    result = answer("am I free today afternoon", [event("Dentist", at(3, 15), at(3, 16))])
    assert result.text.splitlines() == [
        "No, today 13:00–17:00 you have Dentist (15:00–16:00).", "You're free 13:00–15:00, 16:00–17:00.",
    ]


def test_when_am_i_free_lists_the_gaps():
    result = answer("when am I free today", TODAY)
    assert result.text.splitlines()[1] == "You're free 09:30–12:00, 13:00–18:00."


def test_next_event():
    result = answer("what's next", TODAY)
    assert result.text == "Next: Lunch with Anna, today at 12:00 (in 2 h)"
    far = answer("what's next", [event("Flight", at(20, 6, 45), at(20, 9))])
    assert far.text == "Next: Flight, on Sun 20 Dec at 06:45"
    assert answer("what's next", []).text == "Nothing on your calendar in the next 30 days."


def test_duplicates_from_two_calendars_are_listed_once():
    copy = Event("other", "work", "Standup", at(3, 9), at(3, 9, 30), "", False, False)
    result = answer("what's up today", [*TODAY, copy])
    assert result.text.count("Standup") == 1


def test_the_approval_card():
    draft = EventDraft("Dentist", date(2026, 12, 4), *(datetime(2026, 12, 4, 15).time(), datetime(2026, 12, 4, 16).time()))
    assert compose.draft_rows(draft, "Work") == ("Dentist", "Fri 4 Dec · 15:00–16:00", "Work")
    assert compose.draft_sentence(draft, "Work") == "Add “Dentist” on Fri 4 Dec · 15:00–16:00 to Work?"
    weekly = EventDraft("Standup", date(2026, 12, 7), datetime(2026, 12, 7, 9).time(), None, "WEEKLY")
    assert compose.draft_rows(weekly, "Work")[1] == "Every Monday from 7 Dec · 09:00–10:00"
    all_day = EventDraft("Birthday", date(2026, 12, 12))
    assert compose.draft_rows(all_day, "Home")[1] == "Sat 12 Dec · all day"


def test_long_days_are_shortened():
    many = [event(f"Call {index}", at(3, 8) + timedelta(minutes=30 * index), at(3, 8) + timedelta(minutes=30 * index + 20))
            for index in range(12)]
    lines = answer("what's up today", many).text.splitlines()
    assert lines[8] == "+5 more"
