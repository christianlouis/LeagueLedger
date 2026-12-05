#!/usr/bin/env python3
"""Season plan service and ICS rendering (issue #213)."""
from datetime import date, datetime, time, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.calendar_feed import build_calendar, escape_text, fold, public_base_url, sequence_of, uid_host
from app.models import Base, Event, EventPlayer, EventResult, League, Team
from app.quiz_results import (
    STATUS_CANCELLED,
    STATUS_PLANNED,
    adoptable_checkin_night,
    find_or_create_quiz_night,
    find_quiz_night,
    league_standings,
    league_venues,
    night_key,
    recent_result_events,
)
from app.schedule import (
    ScheduleError,
    cancel_night,
    move_night,
    plan_series,
    restore_night,
    series_dates,
    upcoming_nights,
)

SEVEN_PM = time(19, 0)


@pytest.fixture()
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


@pytest.fixture()
def league(db):
    league = League(name="Irish Rover", slug="irish-rover", is_active=True)
    db.add(league)
    db.commit()
    return league


def future(days):
    return date.today() + timedelta(days=days)


def test_series_dates_every_two_weeks():
    assert series_dates(date(2027, 1, 7), 14, count=3) == [date(2027, 1, 7), date(2027, 1, 21), date(2027, 2, 4)]
    assert series_dates(date(2027, 1, 7), 14, until=date(2027, 2, 4)) == [
        date(2027, 1, 7), date(2027, 1, 21), date(2027, 2, 4)]
    # Both given: whichever comes first.
    assert len(series_dates(date(2027, 1, 7), 14, until=date(2027, 12, 31), count=2)) == 2
    assert len(series_dates(date(2027, 1, 7), 14, until=date(2027, 12, 31))) == 26


@pytest.mark.parametrize("kwargs, code", [
    ({"interval_days": 0, "count": 3}, "invalid_interval"),
    ({"interval_days": 14}, "missing_end"),
    ({"interval_days": 14, "count": 61}, "invalid_count"),
    ({"interval_days": 14, "until": date(2026, 1, 1)}, "end_before_start"),
    ({"interval_days": 1, "until": date(2027, 12, 31)}, "too_many"),
    ({"interval_days": 14, "until": date(2031, 1, 1)}, "too_long"),
])
def test_series_dates_rejects_nonsense(kwargs, code):
    interval = kwargs.pop("interval_days")
    with pytest.raises(ScheduleError, match=code):
        series_dates(date(2027, 1, 7), interval, **kwargs)


def test_plan_series_creates_planned_nights_and_skips_existing(db, league):
    days = series_dates(future(7), 14, count=3)
    first = plan_series(db, league, "Irish  Rover", days, SEVEN_PM, "Pub Quiz")
    db.commit()
    assert len(first.created) == 3 and not first.skipped
    event = first.created[0]
    assert event.status == STATUS_PLANNED
    assert event.event_date == datetime.combine(days[0], SEVEN_PM)
    assert event.location == "Irish Rover"
    assert event.quizmaster_id is None
    # Planning again (double submit) creates nothing.
    again = plan_series(db, league, "irish rover", days, SEVEN_PM, "Pub Quiz")
    assert not again.created and len(again.skipped) == 3


def test_planned_nights_never_count(db, league):
    plan_series(db, league, "Irish Rover", series_dates(future(0), 7, count=2), SEVEN_PM, "Pub Quiz")
    db.add(Team(name="Quizzly Bears", league_id=league.id))
    db.commit()
    assert league_venues(db, league.id) == []
    assert recent_result_events(db, league.id) == []
    standings = league_standings(db, league.id)
    assert all(row["quiz_nights"] == 0 for row in standings)


def test_checkin_and_results_reuse_the_planned_night(db, league):
    day = future(0)
    planned = plan_series(db, league, "Irish Rover", [day], SEVEN_PM, "Pub Quiz").created[0]
    db.commit()
    # Check-in of the day joins the planned night instead of opening a new one.
    assert find_or_create_quiz_night(db, league, "irish rover", day).id == planned.id
    # The results form and the webhook find it too.
    assert find_quiz_night(db, league.id, "Irish Rover", day, only_without_results=True).id == planned.id
    assert adoptable_checkin_night(db, league.id, "Irish Rover", day).id == planned.id
    assert db.query(Event).count() == 1


def test_cancelled_night_is_not_found_and_frees_the_day(db, league):
    day = future(0)
    planned = plan_series(db, league, "Irish Rover", [day], SEVEN_PM, "Pub Quiz").created[0]
    cancel_night(db, planned)
    db.commit()
    assert planned.status == STATUS_CANCELLED
    assert planned.external_id is None
    assert find_quiz_night(db, league.id, "Irish Rover", day) is None
    assert adoptable_checkin_night(db, league.id, "Irish Rover", day) is None
    assert upcoming_nights(db, league.id) == []
    assert upcoming_nights(db, league.id, include_cancelled=True) == [planned]
    # The quiz happens after all: a check-in opens a fresh night.
    fresh = find_or_create_quiz_night(db, league, "Irish Rover", day)
    assert fresh.id != planned.id
    db.commit()
    # Restoring would now collide with that night.
    with pytest.raises(ScheduleError, match="date_taken"):
        restore_night(db, planned)


def test_restore_reclaims_the_night_key(db, league):
    planned = plan_series(db, league, "Irish Rover", [future(3)], SEVEN_PM, "Pub Quiz").created[0]
    key = planned.external_id
    cancel_night(db, planned)
    db.commit()
    restore_night(db, planned)
    db.commit()
    assert planned.status == STATUS_PLANNED and planned.external_id == key


def test_move_night(db, league):
    a, b = plan_series(db, league, "Irish Rover", [future(7), future(21)], SEVEN_PM, "Pub Quiz").created
    db.commit()
    move_night(db, a, future(8), time(20, 30))
    db.commit()
    assert a.event_date == datetime.combine(future(8), time(20, 30))
    assert future(8).isoformat() in a.external_id
    with pytest.raises(ScheduleError, match="date_taken"):
        move_night(db, a, future(21), SEVEN_PM)


def test_nights_with_results_or_checkins_are_locked(db, league):
    a, b = plan_series(db, league, "Irish Rover", [future(0), future(14)], SEVEN_PM, "Pub Quiz").created
    team = Team(name="Quizzly Bears", league_id=league.id)
    db.add(team)
    db.flush()
    db.add(EventResult(event_id=a.id, team_id=team.id, points=10, rank=1))
    db.add(EventPlayer(event_id=b.id, team_id=team.id, name="Anna", name_key="anna", source="checkin"))
    db.commit()
    db.refresh(a)
    db.refresh(b)
    with pytest.raises(ScheduleError, match="not_changeable"):
        cancel_night(db, a)
    with pytest.raises(ScheduleError, match="not_changeable"):
        move_night(db, a, future(1), SEVEN_PM)
    with pytest.raises(ScheduleError, match="has_checkins"):
        cancel_night(db, b)


def test_escape_and_fold():
    assert escape_text("a,b;c\\d\ne") == "a\\,b\\;c\\\\d\\ne"
    line = "SUMMARY:" + "Ä" * 60
    folded = fold(line)
    parts = folded.split("\r\n")
    assert all(len(part.encode("utf-8")) <= 75 for part in parts)
    assert all(part.startswith(" ") for part in parts[1:])
    assert "".join([parts[0]] + [p[1:] for p in parts[1:]]) == line


def test_build_calendar():
    body = build_calendar("Irish Rover, Liga", [
        {"uid": "night-1@example.com", "start": datetime(2027, 1, 7, 19, 0), "summary": "Pub Quiz",
         "location": "Irish Rover", "description": "Liga\nhttps://x", "url": "https://x", "cancelled": False},
        {"uid": "night-2@example.com", "start": datetime(2027, 1, 21), "all_day": True, "summary": "Abgesagt: Pub Quiz",
         "cancelled": True},
    ], now=datetime(2026, 12, 5, 12, 0).astimezone())
    assert body.startswith("BEGIN:VCALENDAR\r\n") and body.endswith("END:VCALENDAR\r\n")
    assert "\n" not in body.replace("\r\n", "")
    assert "X-WR-CALNAME:Irish Rover\\, Liga\r\n" in body
    assert "DTSTART;TZID=Europe/Berlin:20270107T190000\r\n" in body
    assert "DTEND;TZID=Europe/Berlin:20270107T220000\r\n" in body
    assert "DTSTART;VALUE=DATE:20270121\r\n" in body
    assert "DESCRIPTION:Liga\\nhttps://x\r\n" in body
    assert "STATUS:CANCELLED\r\n" in body and "STATUS:CONFIRMED\r\n" in body
    assert "TZID:Europe/Berlin" in body


def test_move_with_checkins_only_changes_the_time(db, league):
    night = plan_series(db, league, "Irish Rover", [future(0)], SEVEN_PM, "Pub Quiz").created[0]
    team = Team(name="Quizzly Bears", league_id=league.id)
    db.add(team)
    db.flush()
    db.add(EventPlayer(event_id=night.id, team_id=team.id, name="Anna", name_key="anna", source="checkin"))
    db.commit()
    with pytest.raises(ScheduleError, match="has_checkins_move"):
        move_night(db, night, future(1), SEVEN_PM)
    db.rollback()
    move_night(db, night, future(0), time(20, 15))
    db.commit()
    assert night.event_date == datetime.combine(future(0), time(20, 15))
    assert night.external_id == night_key(league.id, "Irish Rover", future(0))


def test_move_refuses_past_and_far_future_days(db, league):
    night = plan_series(db, league, "Irish Rover", [future(7)], SEVEN_PM, "Pub Quiz").created[0]
    db.commit()
    with pytest.raises(ScheduleError, match="in_past"):
        move_night(db, night, future(-1), SEVEN_PM)
    with pytest.raises(ScheduleError, match="too_long"):
        move_night(db, night, date(9999, 12, 31), SEVEN_PM)


@pytest.mark.parametrize("kwargs", [
    {"start": date(9999, 12, 31), "count": 2},
    {"start": date(9999, 12, 24), "until": date(9999, 12, 31)},
    {"start": None, "until": date(9999, 12, 31)},
    {"start": None, "count": 60, "interval_days": 366},
])
def test_series_dates_far_future_is_a_clean_error(kwargs):
    start = kwargs.pop("start") or future(1)
    interval = kwargs.pop("interval_days", 7)
    with pytest.raises(ScheduleError, match="too_long"):
        series_dates(start, interval, **kwargs)


def test_restore_refuses_past_nights(db, league):
    night = Event(league_id=league.id, name="Pub Quiz", location="Irish Rover", source="manual",
                  event_date=datetime.combine(future(-1), SEVEN_PM), status=STATUS_CANCELLED)
    db.add(night)
    db.commit()
    with pytest.raises(ScheduleError, match="past_night"):
        restore_night(db, night)


def test_losing_the_night_key_race_does_not_fail(db, league, monkeypatch):
    night = plan_series(db, league, "Irish Rover", [future(3)], SEVEN_PM, "Pub Quiz").created[0]
    cancel_night(db, night)
    # A parallel request claimed the key between our check and our write.
    rival = Event(league_id=league.id, name="Pub Quiz", location="Irish Rover", source="manual",
                  event_date=datetime.combine(future(3), SEVEN_PM), status=STATUS_CANCELLED,
                  external_id=night_key(league.id, "Irish Rover", future(3)))
    db.add(rival)
    db.commit()
    real_query = db.query

    class Miss:
        def filter(self, *args):
            return self

        def first(self):
            return None

    monkeypatch.setattr(db, "query", lambda *args: Miss() if len(args) == 1 and args[0] is Event.id else real_query(*args))
    restore_night(db, night)
    db.commit()
    assert night.status == STATUS_PLANNED and night.external_id is None


def test_ics_metadata_helpers(monkeypatch):
    class Req:
        base_url = "http://internal:8000/"

    monkeypatch.delenv("LEAGUELEDGER_BASE_URL", raising=False)
    monkeypatch.delenv("APP_BASE_URL", raising=False)
    assert public_base_url(Req()) == "http://internal:8000"
    monkeypatch.setenv("APP_BASE_URL", "https://Quiz.example.org/")
    assert public_base_url(Req()) == "https://Quiz.example.org"
    assert uid_host(public_base_url(Req())) == "quiz.example.org"
    assert sequence_of(None, None) == 0
    assert sequence_of(datetime(2027, 1, 1, 12), datetime(2027, 1, 1, 12, 1, 30)) == 90
    body = build_calendar("Liga", [{"uid": "night-1@x", "start": datetime(2027, 1, 7, 19), "summary": "Quiz",
                                    "last_modified": datetime(2026, 12, 1, 10, 0, 5), "sequence": 7}],
                          now=datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc))
    assert "DTSTAMP:20261205T120000Z\r\n" in body
    assert "LAST-MODIFIED:20261201T100005Z\r\n" in body
    assert "SEQUENCE:7\r\n" in body
