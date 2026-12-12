"""Season plan: quiz nights announced in advance (issue #213).

A planned night is an ``Event`` with ``status = "planned"`` and no results.
It carries the same night key (``Event.external_id``) as a night opened by
player check-ins, so check-ins, the results form and the webhook all fill the
planned event instead of creating a second one. Planned and cancelled nights
never count: league tables, players and night pages only look at published
nights with results.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import List, Optional

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import localtime
from .models import Event, EventAttendee, EventPlayer, EventResult, League, Team
from .pubs import league_frozen
from .quiz_results import (
    MANUAL_SOURCE,
    STATUS_CANCELLED,
    STATUS_PLANNED,
    STATUS_PUBLISHED,
    is_trial_night,
    night_key,
    normalize_venue,
    not_trial_night,
)

DEFAULT_INTERVAL_DAYS = 14
DEFAULT_START_TIME = time(19, 0)
MAX_INTERVAL_DAYS = 366
MAX_SERIES_NIGHTS = 60
MAX_PLAN_YEARS = 3
NAME_MAX = 100
VENUE_MAX = 200
QUIZMASTER_MAX = 100


class ScheduleError(ValueError):
    """Raised when a plan or a change to a planned night is not possible."""


@dataclass
class SeriesResult:
    created: List[Event] = field(default_factory=list)
    skipped: List[date] = field(default_factory=list)


def plan_horizon(today: Optional[date] = None) -> date:
    """The last day a night may be planned on: ``MAX_PLAN_YEARS`` from today."""
    return (today or localtime.local_today()) + timedelta(days=MAX_PLAN_YEARS * 366)


def check_horizon(day: Optional[date], today: Optional[date] = None) -> None:
    """Refuse days beyond the plan horizon (also keeps date arithmetic clear of ``date.max``)."""
    if day is not None and day > plan_horizon(today):
        raise ScheduleError("too_long")


def series_dates(start: date, interval_days: int, until: Optional[date] = None,
                 count: Optional[int] = None) -> List[date]:
    """Every ``interval_days`` from ``start`` until ``until`` (inclusive) or ``count`` dates."""
    check_horizon(start)
    check_horizon(until)
    if interval_days is None or not 1 <= interval_days <= MAX_INTERVAL_DAYS:
        raise ScheduleError("invalid_interval")
    if count is None and until is None:
        raise ScheduleError("missing_end")
    if count is not None and not 1 <= count <= MAX_SERIES_NIGHTS:
        raise ScheduleError("invalid_count")
    if until is not None:
        if until < start:
            raise ScheduleError("end_before_start")
        if (until - start).days > MAX_PLAN_YEARS * 366:
            raise ScheduleError("too_long")
    days: List[date] = []
    day = start
    horizon = plan_horizon()
    while (until is None or day <= until) and (count is None or len(days) < count):
        if day > horizon:
            raise ScheduleError("too_long")
        days.append(day)
        if len(days) > MAX_SERIES_NIGHTS:
            raise ScheduleError("too_many")
        try:
            day += timedelta(days=interval_days)
        except OverflowError:
            raise ScheduleError("too_long") from None
    return days


def _night_on(db: Session, league_id: int, venue: str, day: date, exclude_id: Optional[int] = None,
              include_cancelled: bool = False) -> Optional[Event]:
    """Any night of the league at ``venue`` on ``day`` (cancelled ones only if asked)."""
    start = datetime.combine(day, time.min)
    key = normalize_venue(venue)
    query = db.query(Event).filter(Event.league_id == league_id, Event.event_date >= start,
                                   Event.event_date < start + timedelta(days=1),
                                   not_trial_night())  # a setup-wizard trial night never blocks a day
    if not include_cancelled:
        query = query.filter((Event.status == None) | (Event.status != STATUS_CANCELLED))  # noqa: E711
    for event in query.order_by(Event.id):
        if event.id != exclude_id and normalize_venue(event.location) == key:
            return event
    return None


QUIZ_SET_MAX = 40


def clean_quiz_set(value: Optional[str]) -> Optional[str]:
    """Question set of a night, e.g. "117" (a leading "#" is dropped)."""
    text = " ".join((value or "").split()).lstrip("#").strip()
    return text[:QUIZ_SET_MAX] or None


def teams_who_played(db: Session, league_id: int, quiz_set: Optional[str]) -> List[str]:
    """Teams of the league with a published result on a night with ``quiz_set``."""
    if not quiz_set:
        return []
    rows = (
        db.query(Team.name)
        .join(EventResult, EventResult.team_id == Team.id)
        .join(Event, Event.id == EventResult.event_id)
        .filter(Event.league_id == league_id, Event.status == STATUS_PUBLISHED,
                func.lower(Event.quiz_set) == quiz_set.lower())
        .distinct()
        .all()
    )
    return sorted({name for (name,) in rows}, key=str.casefold)


def clean_quizmaster(value: Optional[str]) -> Optional[str]:
    """Public quizmaster name for announcements (optional, free text)."""
    return " ".join((value or "").split())[:QUIZMASTER_MAX] or None


def plan_series(db: Session, league: League, venue: str, days: List[date], start_time: time,
                name: str, quizmaster: Optional[str] = None) -> SeriesResult:
    """Create a planned night on each of ``days`` (caller commits).

    Days that already have a night at the venue (planned, cancelled, opened by
    check-ins or with results) are skipped, so planning twice is harmless.
    """
    venue = " ".join((venue or "").split())[:VENUE_MAX]
    name = " ".join((name or "").split())[:NAME_MAX]
    if not venue:
        raise ScheduleError("missing_venue")
    if not name:
        raise ScheduleError("missing_name")
    if league_frozen(league):
        raise ScheduleError("frozen")
    result = SeriesResult()
    for day in days:
        if _night_on(db, league.id, venue, day, include_cancelled=True) is not None:
            result.skipped.append(day)
            continue
        event = Event(
            league_id=league.id,
            name=name,
            location=venue,
            event_date=datetime.combine(day, start_time),
            source=MANUAL_SOURCE,
            external_id=night_key(league.id, venue, day),
            status=STATUS_PLANNED,
            quizmaster_name=clean_quizmaster(quizmaster),
        )
        try:
            with db.begin_nested():
                db.add(event)
                db.flush()
        except IntegrityError:
            # A check-in or a parallel plan claimed this night a moment ago.
            result.skipped.append(day)
            continue
        result.created.append(event)
    return result


def _require_changeable(event: Event, status: str) -> None:
    if event.status != status or event.results:
        raise ScheduleError("not_changeable")


def _lock(db: Session, event: Event) -> None:
    """Lock the night's row and reload it, so a check-in cannot slip in between check and change.

    On MySQL ``SELECT ... FOR UPDATE`` also blocks inserting check-ins for the
    night (the foreign key check needs a shared lock on the row) until commit.
    """
    db.query(Event).filter(Event.id == event.id).with_for_update().populate_existing().one()
    db.expire(event, ["results", "players", "attendees"])


def _has_checkins(db: Session, event: Event) -> bool:
    players = db.query(EventPlayer.id).filter(EventPlayer.event_id == event.id).first()
    return players is not None or db.query(EventAttendee.id).filter(
        EventAttendee.event_id == event.id).first() is not None


def _has_bookings(db: Session, event: Event) -> bool:
    from .bookings import has_bookings
    return has_bookings(db, event)


def _require_not_past(day: date) -> None:
    if day < localtime.local_today():
        raise ScheduleError("in_past")


def move_night(db: Session, event: Event, day: date, start_time: time) -> None:
    """Move a planned night to another day and/or time (caller commits).

    Once players have checked in, only the time of the same day may change:
    moving the night to another day would carry their check-ins along.
    """
    _require_not_past(day)
    check_horizon(day)
    _lock(db, event)
    _require_changeable(event, STATUS_PLANNED)
    if day != event.event_date.date() and _has_checkins(db, event):
        raise ScheduleError("has_checkins_move")
    if day != event.event_date.date() and _has_bookings(db, event):
        raise ScheduleError("has_bookings")
    if _night_on(db, event.league_id, event.location or "", day, exclude_id=event.id) is not None:
        raise ScheduleError("date_taken")
    event.event_date = datetime.combine(day, start_time)
    _claim_night_key(db, event)
    from .winner_cards import sync_card_expiry

    sync_card_expiry(db, event)  # printed winner cards stay valid CARD_VALID_DAYS (one week) after the new date


def cancel_night(db: Session, event: Event) -> None:
    """Cancel a planned night (caller commits). It keeps its row, but gives up its night key."""
    _lock(db, event)
    _require_changeable(event, STATUS_PLANNED)
    if _has_checkins(db, event):
        raise ScheduleError("has_checkins")
    if _has_bookings(db, event):
        raise ScheduleError("has_bookings")
    event.status = STATUS_CANCELLED
    event.external_id = None


def restore_night(db: Session, event: Event) -> None:
    """Undo a cancellation of a night that is still ahead (caller commits)."""
    _lock(db, event)
    _require_changeable(event, STATUS_CANCELLED)
    if event.event_date.date() < localtime.local_today():
        raise ScheduleError("past_night")
    if _night_on(db, event.league_id, event.location or "", event.event_date.date(),
                 exclude_id=event.id) is not None:
        raise ScheduleError("date_taken")
    event.status = STATUS_PLANNED
    _claim_night_key(db, event)


def _claim_night_key(db: Session, event: Event) -> None:
    """Give the night its key, unless another night holds it.

    The check and the write race with check-ins and webhooks; the unique
    constraint decides. Losing that race leaves the night without a key (it
    is still listed and editable) instead of failing the whole request.
    """
    key = night_key(event.league_id, event.location or "", event.event_date.date())
    if event.external_id == key:
        return
    taken = db.query(Event.id).filter(Event.source == event.source, Event.external_id == key,
                                      Event.id != event.id).first()
    if taken:
        event.external_id = None
        return
    try:
        with db.begin_nested():
            event.external_id = key
            db.flush()
    except IntegrityError:
        event.external_id = None


def today_start(now: Optional[datetime] = None) -> datetime:
    """Midnight of today at the pub (``TZ_LOCAL``), not of the server's UTC day."""
    return datetime.combine((now or localtime.local_now()).date(), time.min)


def upcoming_nights(db: Session, league_id: int, venue: Optional[str] = None, limit: Optional[int] = 5,
                    include_cancelled: bool = False, since: Optional[datetime] = None) -> List[Event]:
    """Planned nights from today on (``since``), soonest first.

    Cancelled nights are only included for managers (``include_cancelled``).
    """
    statuses = [STATUS_PLANNED, STATUS_CANCELLED] if include_cancelled else [STATUS_PLANNED]
    query = (
        db.query(Event)
        .filter(Event.league_id == league_id, Event.status.in_(statuses),
                Event.event_date >= (since or today_start()))
        .order_by(Event.event_date, Event.id)
    )
    if venue:
        query = query.filter(func.lower(func.trim(Event.location)) == venue.strip().lower())
    if limit is not None:
        query = query.limit(limit)
    return query.all()


def has_time(event: Event) -> bool:
    """Nights planned without a time (or opened by check-ins) sit at midnight."""
    return event.event_date is not None and event.event_date.time() != time.min


def next_nights_json(events: List[Event]) -> List[dict]:
    """Public view of planned nights: no quizmaster, no players, no ids that grant anything."""
    from .calendar_feed import local_iso

    return [
        {
            "date": event.event_date.date().isoformat(),
            "time": event.event_date.strftime("%H:%M") if has_time(event) else None,
            "start": local_iso(event.event_date) if has_time(event) else None,
            "name": event.name,
            "venue": event.location,
        }
        for event in events
    ]


def rename_venue(db: Session, league_id: int, old: str, new: str) -> int:
    """Rename a venue on every night of a league (e.g. "The Irish Rover, Großneumarkt 8" -> "Irish Rover").

    Venue names are how nights are matched to pubs, publicans, brands and check-in posters,
    so a typo or an address in the name hides the nights there. Refuses when a night of the
    old name falls on a day that already has a night under the new name. Returns the count.
    """
    old_key, new_name = normalize_venue(old), " ".join((new or "").split())[:VENUE_MAX]
    if not old_key or not new_name:
        raise ScheduleError("missing_venue")
    nights = db.query(Event).filter(Event.league_id == league_id).all()
    moving = [night for night in nights if normalize_venue(night.location) == old_key]
    if normalize_venue(new_name) == old_key:
        for night in moving:
            night.location = new_name
        return len(moving)
    # A setup-wizard trial night moves along but never collides (it is not a real night).
    taken = {night.event_date.date() for night in nights
             if normalize_venue(night.location) == normalize_venue(new_name) and night.event_date
             and not is_trial_night(night)}
    if any(night.event_date and night.event_date.date() in taken and not is_trial_night(night)
           for night in moving):
        raise ScheduleError("venue_collision")
    for night in moving:
        night.location = new_name
    return len(moving)
