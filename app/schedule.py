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

from .models import Event, League
from .quiz_results import (
    MANUAL_SOURCE,
    STATUS_CANCELLED,
    STATUS_PLANNED,
    night_key,
    normalize_venue,
)

DEFAULT_INTERVAL_DAYS = 14
DEFAULT_START_TIME = time(19, 0)
MAX_INTERVAL_DAYS = 366
MAX_SERIES_NIGHTS = 60
MAX_PLAN_YEARS = 3
NAME_MAX = 100
VENUE_MAX = 200


class ScheduleError(ValueError):
    """Raised when a plan or a change to a planned night is not possible."""


@dataclass
class SeriesResult:
    created: List[Event] = field(default_factory=list)
    skipped: List[date] = field(default_factory=list)


def series_dates(start: date, interval_days: int, until: Optional[date] = None,
                 count: Optional[int] = None) -> List[date]:
    """Every ``interval_days`` from ``start`` until ``until`` (inclusive) or ``count`` dates."""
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
    while (until is None or day <= until) and (count is None or len(days) < count):
        days.append(day)
        if len(days) > MAX_SERIES_NIGHTS:
            raise ScheduleError("too_many")
        day += timedelta(days=interval_days)
    return days


def _night_on(db: Session, league_id: int, venue: str, day: date, exclude_id: Optional[int] = None,
              include_cancelled: bool = False) -> Optional[Event]:
    """Any night of the league at ``venue`` on ``day`` (cancelled ones only if asked)."""
    start = datetime.combine(day, time.min)
    key = normalize_venue(venue)
    query = db.query(Event).filter(Event.league_id == league_id, Event.event_date >= start,
                                   Event.event_date < start + timedelta(days=1))
    if not include_cancelled:
        query = query.filter((Event.status == None) | (Event.status != STATUS_CANCELLED))  # noqa: E711
    for event in query.order_by(Event.id):
        if event.id != exclude_id and normalize_venue(event.location) == key:
            return event
    return None


def plan_series(db: Session, league: League, venue: str, days: List[date], start_time: time,
                name: str) -> SeriesResult:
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


def move_night(db: Session, event: Event, day: date, start_time: time) -> None:
    """Move a planned night to another day and/or time (caller commits)."""
    _require_changeable(event, STATUS_PLANNED)
    if _night_on(db, event.league_id, event.location or "", day, exclude_id=event.id) is not None:
        raise ScheduleError("date_taken")
    event.event_date = datetime.combine(day, start_time)
    _claim_night_key(db, event)


def cancel_night(db: Session, event: Event) -> None:
    """Cancel a planned night (caller commits). It keeps its row, but gives up its night key."""
    _require_changeable(event, STATUS_PLANNED)
    if event.players or event.attendees:
        raise ScheduleError("has_checkins")
    event.status = STATUS_CANCELLED
    event.external_id = None


def restore_night(db: Session, event: Event) -> None:
    """Undo a cancellation (caller commits)."""
    _require_changeable(event, STATUS_CANCELLED)
    if _night_on(db, event.league_id, event.location or "", event.event_date.date(),
                 exclude_id=event.id) is not None:
        raise ScheduleError("date_taken")
    event.status = STATUS_PLANNED
    _claim_night_key(db, event)


def _claim_night_key(db: Session, event: Event) -> None:
    key = night_key(event.league_id, event.location or "", event.event_date.date())
    taken = db.query(Event.id).filter(Event.source == event.source, Event.external_id == key,
                                      Event.id != event.id).first()
    event.external_id = None if taken else key


def today_start(now: Optional[datetime] = None) -> datetime:
    return datetime.combine((now or datetime.now()).date(), time.min)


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
