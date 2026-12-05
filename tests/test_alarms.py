"""Alarms and timed reminders on the calendar: what is read from what was
said, and what each command does (voice_incubator/alarms.py, and the English
calendar words, voice_incubator/languages/en/calendar.py)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from voice_incubator import alarms, languages

TZ = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 10, 21, 14, 0, tzinfo=TZ)  # a Wednesday afternoon


@pytest.fixture(autouse=True)
def english():
    languages.use("en")


def calendar():
    return languages.current().calendar


@pytest.mark.parametrize(
    ("said", "alarm", "start", "rrule", "rest"),
    [
        ("for 7 am tomorrow", True, "2026-10-22 07:00", None, ""),
        ("for seven thirty", True, "2026-10-21 19:30", None, ""),  # the next 7:30 to come round
        ("for half past six tomorrow morning", True, "2026-10-22 06:30", None, ""),
        ("for 6 on saturday", True, "2026-10-24 06:00", None, ""),  # another day: the morning
        ("for every weekday at 6:45", True, "2026-10-22 06:45", "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR", ""),
        ("in 20 minutes", True, "2026-10-21 14:20", None, ""),
        ("at 5 pm to call my mom", False, "2026-10-21 17:00", None, "to call my mom"),
        ("to call my mom at 5", False, "2026-10-21 17:00", None, "to call my mom"),
        ("that the plumber comes at 3 on friday", False, "2026-10-23 15:00", None, "that the plumber comes"),
        ("to take out the trash every tuesday at 7 pm", False, "2026-10-27 19:00", "FREQ=WEEKLY;BYDAY=TU",
         "to take out the trash"),
        ("in 10 minutes to check the oven", False, "2026-10-21 14:10", None, "to check the oven"),
    ],
)
def test_when(said, alarm, start, rrule, rest):
    found = calendar().when(said, NOW, alarm=alarm)
    assert found is not None
    assert found.start == datetime.fromisoformat(start).replace(tzinfo=TZ)
    assert found.rrule == rrule and found.rest.strip() == rest


@pytest.mark.parametrize(
    ("said", "alarm", "start", "rest"),
    [
        # A length alone is from now: speech-to-text, or the free text's edge, drops the "in".
        ("8 hours", True, "2026-10-21 22:00", ""),
        ("10 minutes to check the oven", False, "2026-10-21 14:10", "to check the oven"),
        # "tomorrow" split by speech-to-text, its "to" taken for the reminder's.
        ("seven pm to morrow", True, "2026-10-22 19:00", ""),
        ("morrow at nine to call the dentist", False, "2026-10-22 09:00", "to call the dentist"),
        ("to night at 10", True, "2026-10-21 22:00", ""),
        # ... but not "to night" that is no day.
        ("to go to night school at 7", False, "2026-10-21 19:00", "to go to night school"),
        # Speech-to-text's "seven hundred thirty".
        ("for seven hundred thirty", True, "2026-10-21 19:30", ""),
        # A length that is the reminder's, before its time.
        ("to rest for 10 minutes at 5 pm", False, "2026-10-21 17:00", "to rest for 10 minutes"),
        # Times not written as a clock: "five fifty", "five oh one", "five seventeen".
        ("5.50", True, "2026-10-21 17:50", ""),
        ("5-0-1", True, "2026-10-21 17:01", ""),
        ("517", True, "2026-10-21 17:17", ""),
        ("1930", True, "2026-10-21 19:30", ""),
        ("5-0-1 tomorrow", True, "2026-10-22 05:01", ""),
        ("to call mom at 517", False, "2026-10-21 17:17", "to call mom"),
        ("to call mom 5.50 pm", False, "2026-10-21 17:50", "to call mom"),
        # Am and pm with dots.
        ("7 a.m.", True, "2026-10-22 07:00", ""),
        ("at 7 A.M. tomorrow", True, "2026-10-22 07:00", ""),
        ("7a.m.", True, "2026-10-22 07:00", ""),
        ("5.50 p.m.", True, "2026-10-21 17:50", ""),
        ("at 9 p.m. to call mom", False, "2026-10-21 21:00", "to call mom"),
        # Number words joined by hyphens (#53): not 11 o'clock with a word that's no time.
        ("eleven fifty-five", True, "2026-10-21 23:55", ""),
        ("Eleven Fifty-Five.", True, "2026-10-21 23:55", ""),
        ("seven-thirty tomorrow", True, "2026-10-22 07:30", ""),
        ("seven-oh-five tomorrow", True, "2026-10-22 07:05", ""),
        ("twenty-five past six tomorrow", True, "2026-10-22 06:25", ""),
        ("in twenty-five minutes", True, "2026-10-21 14:25", ""),
        # ... and only number words.
        ("at five forty-five to call my mother-in-law", False, "2026-10-21 17:45", "to call my mother-in-law"),
        # "In 3 days" says the day; its number is no hour.
        ("in 3 days at 7", True, "2026-10-24 07:00", ""),
        ("at 7 in twenty-one days", True, "2026-11-11 07:00", ""),
        ("in two days at 7 am to call mom", False, "2026-10-23 07:00", "to call mom"),
    ],
)
def test_what_speech_to_text_makes_of_it(said, alarm, start, rest):
    found = calendar().when(said, NOW, alarm=alarm)
    assert found is not None
    assert found.start == datetime.fromisoformat(start).replace(tzinfo=TZ) and found.rest == rest


def test_an_hours_leading_zero():
    reading = languages.current().reading
    assert reading.clock("oh seven hundred") == (7, 0, None)
    assert reading.clock("zero seven thirty") == (7, 30, None)
    assert reading.clock("seven oh five") == (7, 5, None)


def test_no_time_is_none():
    assert calendar().when("to call mom", NOW) is None
    # A number in a reminder is its time only where it can be nothing else.
    assert calendar().when("to call room 517", NOW) is None
    assert calendar().when("to pay 5.50 to dad", NOW) is None
    assert calendar().when("", NOW, alarm=True) is None
    # A day but no time: asked when, not read as 3 o'clock.
    assert calendar().when("in 3 days", NOW, alarm=True) is None
    assert calendar().wants_time("to call mom in twenty-one days")


def test_what_is_said_back():
    assert calendar().what("to call my mom") == "call your mom"
    assert calendar().what("that me and my sister are out") == "you and your sister are out"


def _event(uid, hour, minute=0, days=1, kind="alarm", rrule=None, summary="Alarm"):
    start = NOW.replace(hour=hour, minute=minute) + timedelta(days=days)
    return alarms.Event(uid, start, summary, kind, rrule=rrule)


def test_alarm():
    plan = alarms.plan("alarm", {"time": "7:30 tomorrow"}, NOW, [], [])
    assert plan.outcome == "done" and plan.speech == "Set an alarm for 7:30 AM tomorrow."
    # On the hour without ":00", and so said "seven P M" (tts.said_as says ":07" as "oh seven").
    assert calendar().alarm_due("Alarm", NOW.replace(hour=17)) == "It's 5 PM."
    assert calendar().alarm_due("Alarm", NOW.replace(hour=17, minute=7)) == "It's 5:07 PM."
    assert plan.create == {"kind": "alarm", "summary": "Alarm", "start": NOW.replace(hour=7, minute=30) + timedelta(days=1),
                           "rrule": None}
    assert alarms.plan("alarm", {}, NOW, [], []).outcome == "missing_time"


def test_an_alarm_set_already_is_not_set_twice():
    """#54: one that rings then already -- the same, or a repeating one on its
    next time -- is said, not added again."""
    half_seven = _event("1", 7, 30)
    weekdays = _event("2", 7, rrule="FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR")  # next: tomorrow, a Thursday
    plan = alarms.plan("alarm", {"time": "7:30 tomorrow"}, NOW, [half_seven], [])
    assert plan.outcome == "already" and plan.create is None
    assert plan.speech == "There's already an alarm set for 7:30 AM tomorrow."
    plan = alarms.plan("alarm", {"time": "7 tomorrow"}, NOW, [half_seven, weekdays], [])
    assert plan.outcome == "already" and plan.speech == "There's already an alarm set for 7 AM every weekday."
    assert alarms.plan("alarm", {"time": "every weekday at 7"}, NOW, [weekdays], []).outcome == "already"
    # Another time, another day, or a repeat of its own: set.
    for said in ("7:30 pm tomorrow", "7:30 on friday", "every day at 7"):
        assert alarms.plan("alarm", {"time": said}, NOW, [half_seven, weekdays], []).create is not None, said


@pytest.mark.parametrize("code", languages.codes())
def test_every_language_says_an_alarm_is_set_already(code):
    languages.use(code)
    said = alarms.outcome_examples()["alarm"]
    assert said["already"] and said["already"] != said["done"]


def test_reminder_with_or_without_a_time():
    plan = alarms.plan("reminder", {"reminder": "at 5 pm to call my mom"}, NOW, [], [], todo=True)
    assert plan.outcome == "done" and plan.create["summary"] == "Call your mom"
    # Without a time: on the to-do list, if there is one; else it asks when.
    listed = alarms.plan("reminder", {"reminder": "to buy milk"}, NOW, [], [], todo=True)
    assert listed.outcome == "listed" and listed.todo == "buy milk" and listed.create is None
    assert alarms.plan("reminder", {"reminder": "to buy milk"}, NOW, [], []).outcome == "missing_time"
    # A day but no time asks for one rather than listing it.
    assert alarms.plan("reminder", {"reminder": "to buy milk tomorrow"}, NOW, [], [], todo=True).outcome == "missing_time"
    assert alarms.plan("reminder", {"reminder": "at 5"}, NOW, [], [], todo=True).outcome == "missing_reminder"


def test_cancel_picks_the_alarm():
    seven, seven_pm = _event("1", 7), _event("2", 19)
    weekdays = _event("3", 6, 30, rrule="FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR")
    # Without am or pm, either.
    plan = alarms.plan("cancel_alarm", {"time": "7"}, NOW, [seven, weekdays], [])
    assert plan.outcome == "done" and plan.delete == [seven]
    assert alarms.plan("cancel_alarm", {"time": "7"}, NOW, [seven, seven_pm], []).outcome == "ambiguous"
    assert alarms.plan("cancel_alarm", {"time": "7 pm"}, NOW, [seven, seven_pm], []).delete == [seven_pm]
    assert alarms.plan("cancel_alarm", {"time": "7 a.m."}, NOW, [seven, seven_pm], []).delete == [seven]
    assert alarms.plan("cancel_alarm", {"time": "6-30"}, NOW, [seven, weekdays], []).delete == [weekdays]
    assert alarms.plan("cancel_alarm", {"time": "630"}, NOW, [seven, weekdays], []).delete == [weekdays]
    assert alarms.plan("cancel_alarm", {"time": "8"}, NOW, [seven], []).outcome == "not_found"
    which = alarms.plan("cancel_alarm", {}, NOW, [seven, weekdays], [])
    assert which.outcome == "ambiguous" and [c["id"] for c in which.choices] == ["1", "3"]
    assert which.question.startswith("The ") and which.question.endswith(" alarm?") and " or " in which.question
    # "Both": each of them.
    assert alarms.plan("cancel_alarm", {}, NOW, [seven, weekdays], [], every=True).delete == [seven, weekdays]
    assert alarms.plan("cancel_alarm", {}, NOW, [weekdays], []).delete == [weekdays]
    assert alarms.plan("cancel_alarm", {}, NOW, [], []).outcome == "no_alarms"


def test_cancel_picks_the_reminder():
    call = _event("1", 17, days=0, kind="reminder", summary="Call your mom")
    dentist = _event("2", 9, days=1, kind="reminder", summary="Call the dentist")
    garbage = _event("3", 8, days=6, kind="reminder", summary="Take out the garbage")
    every = [call, dentist, garbage]

    def cancel(text, reminders=every):
        return alarms.plan("cancel_reminder", {"reminder": text} if text is not None else {}, NOW, [], reminders)

    # By what it is about, as said ("my" for "your"), or close to it.
    assert cancel("to call my mom").delete == [call]
    assert cancel("about the dentist").delete == [dentist]
    assert cancel("take out the garbage on Tuesday").delete == [garbage]
    assert cancel("to take out the garbich").delete == [garbage]
    # By when: a time (am or pm when it doesn't say), a day.
    assert cancel("at 5").delete == [call]
    assert cancel("for tomorrow").delete == [dentist]
    # Both "call"s fit "to call": it asks which.
    assert cancel("to call").outcome == "ambiguous"
    assert cancel(None).outcome == "ambiguous"
    assert cancel(None, [call]).delete == [call]
    missing = cancel("to feed the cat")
    assert missing.outcome == "not_found" and missing.speech.startswith("There's no reminder like that.")
    assert cancel("at 7 pm").outcome == "not_found"
    assert cancel("to call mom", []).outcome == "no_reminders"
    done = cancel("to call mom")
    assert done.speech == "Cancelled the reminder at 5 PM: Call your mom."


def test_cancel_alarm_by_its_day():
    seven, monday = _event("1", 7), _event("2", 7, days=5)
    assert alarms.plan("cancel_alarm", {"time": "tomorrow"}, NOW, [seven, monday], []).delete == [seven]
    assert alarms.plan("cancel_alarm", {"time": "7"}, NOW, [seven, monday], []).outcome == "ambiguous"


def test_status():
    plan = alarms.plan("alarm_status", {}, NOW, [_event("1", 7)], [])
    assert plan.speech == "You have an alarm at 7 AM tomorrow."
    assert alarms.plan("alarm_status", {}, NOW, [], []).speech == "No alarms are set."
    call = _event("2", 17, days=0, kind="reminder", summary="Call mom")
    assert "Call mom" in alarms.plan("reminder_status", {}, NOW, [], [call]).speech
    assert alarms.plan("reminder_status", {}, NOW, [], []).outcome == "no_reminders"


def test_events_from_home_assistant():
    raw = {"uid": "u1", "summary": "Alarm", "start": "2026-10-22T07:00:00+02:00", "end": "2026-10-22T07:05:00+02:00",
           "description": "Set by voice on Kitchen. [voice_incubator:alarm:aabbccddeeff]"}
    event = alarms.parse_event(raw, TZ)
    assert event.kind == "alarm" and event.place == "aabbccddeeff" and event.start.hour == 7
    # Set before the rename: the same.
    old = alarms.parse_event({**raw, "description": "Set by voice on Kitchen. [voice_labs:reminder:kitchen]"}, TZ)
    assert old.kind == "reminder" and old.place == "kitchen"
    # Added in Home Assistant: a reminder for every satellite.
    added = alarms.parse_event({**raw, "description": None, "summary": "Water the plants"}, TZ)
    assert added.kind == "reminder" and added.place is None
    # All day: nothing to go off at.
    assert alarms.parse_event({**raw, "start": "2026-10-22", "end": "2026-10-23"}, TZ) is None
    # Over REST, times are objects.
    rest = alarms.parse_event({**raw, "start": {"dateTime": raw["start"]}, "end": {"dateTime": raw["end"]}}, TZ)
    assert rest.start == event.start
    assert alarms.parse_event({**raw, "start": {"date": "2026-10-22"}, "end": {"date": "2026-10-23"}}, TZ) is None


def test_the_calendar_from_before_the_rename():
    """The "Voice Labs" calendar is used while there is no "Voice Incubator" one."""

    class Hass:
        def __init__(self, titles: list[str]) -> None:
            self.titles = titles

        async def config_entries(self, domain: str) -> list[dict]:
            return [{"entry_id": t, "title": t} for t in self.titles] if domain == "local_calendar" else []

        async def call(self, message: dict) -> list[dict]:
            return [{"entity_id": "calendar." + t.lower().replace(" ", "_"), "config_entry_id": t} for t in self.titles]

    cal = alarms.AlarmCalendar.__new__(alarms.AlarmCalendar)
    cal.hass = Hass(["Family", "Voice Labs"])
    assert asyncio.run(cal._find()) == "calendar.voice_labs"
    cal.hass = Hass(["Voice Labs", "Voice Incubator"])
    assert asyncio.run(cal._find()) == "calendar.voice_incubator"
    cal.hass = Hass(["Family"])
    assert asyncio.run(cal._find()) is None


def test_upcoming_is_each_once_and_the_areas_own():
    cal = alarms.AlarmCalendar.__new__(alarms.AlarmCalendar)
    cal.tz = TZ
    cal.owner = lambda place: place
    soon = datetime.now(TZ) + timedelta(hours=1)
    cal.events = [
        alarms.Event("a", soon, "Alarm", "alarm", "kitchen", rrule="FREQ=DAILY", recurrence_id="1"),
        alarms.Event("a", soon + timedelta(days=1), "Alarm", "alarm", "kitchen", rrule="FREQ=DAILY", recurrence_id="2"),
        alarms.Event("b", soon, "Alarm", "alarm", "bedroom"),
        alarms.Event("c", soon - timedelta(hours=2), "Alarm", "alarm", "kitchen"),
    ]
    assert [e.uid for e in cal.upcoming("alarm", "kitchen")] == ["a"]
    assert [e.uid for e in cal.upcoming("alarm")] == ["a", "b"]
    # One set before alarms were the area's, marked with its satellite: the
    # satellite's area's now.
    cal.events.append(alarms.Event("d", soon, "Alarm", "alarm", "aabbccddeeff"))
    cal.owner = lambda place: {"aabbccddeeff": "kitchen"}.get(place, place)
    assert [e.uid for e in cal.upcoming("alarm", "kitchen")] == ["a", "d"]
    assert [e.uid for e in cal.upcoming("alarm", "bedroom")] == ["b"]
