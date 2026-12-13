#!/usr/bin/env python3
"""Service functions behind the public API v1 (#177).

Plain functions that take a DB session and return JSON-ready dicts, so the
HTTP router (``app.views.api_v1``) and the MCP server (#178) share them.

Data rules (no cross-league leakage, nothing private):

* Only active leagues that are not pub-group tables are visible.
* Nights: only published nights with results ("past") and planned nights
  ("upcoming") of *that* league. Drafts, cancelled nights and setup-wizard
  trial nights never appear. A night id of another league is a 404.
* No quizmaster accounts, players' accounts, e-mails, bookings or QR codes in
  read responses. The player table is the one the league page shows (players
  who hid their points are left out by ``build_tables``).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, time
from typing import List, Optional

from sqlalchemy.orm import Session, selectinload

from . import localtime
from .calendar_feed import local_iso
from .league_tables import build_tables, standings_window, tables_json
from .models import Event, EventResult, League
from .night_report import night_rows
from .quiz_results import (
    STATUS_CANCELLED,
    STATUS_DRAFT,
    STATUS_PLANNED,
    league_venues,
    not_trial_night,
    placement_table,
    published_only,
)
from .schedule import (
    NAME_MAX,
    QUIZMASTER_MAX,
    VENUE_MAX,
    ScheduleError,
    check_horizon,
    has_time,
    plan_series,
    today_start,
    upcoming_nights,
)
from .seasons import STAGE_FULL, current_season, league_seasons

MAX_LIMIT = 200
MAX_NIGHTS = 100
WHEN_VALUES = ("upcoming", "past")


class ApiError(Exception):
    """An error the router turns into ``{"error": code}`` with ``status``."""

    def __init__(self, code: str, status: int = 400, **extra):
        super().__init__(code)
        self.code = code
        self.status = status
        self.extra = extra


# --------------------------------------------------------------------------- #
# Leagues
# --------------------------------------------------------------------------- #

def visible_leagues_query(db: Session):
    return db.query(League).filter(League.is_active == True,  # noqa: E712
                                   League.pub_group_id.is_(None))


def get_league(db: Session, slug: str) -> League:
    league = visible_leagues_query(db).filter(League.slug == (slug or "").lower()).first()
    if league is None:
        raise ApiError("unknown_league", 404)
    return league


def league_summary(league: League, base_url: str = "") -> dict:
    pub = league.pub
    return {
        "name": league.name,
        "slug": league.slug,
        "publisher": league.publisher_name,
        "pub": None if pub is None or not pub.is_active else {
            "name": pub.name, "slug": pub.slug, "city": pub.city, "website": pub.website,
            "url": f"{base_url}/pubs/{pub.slug}" if base_url else None,
        },
        "url": f"{base_url}/leagues/{league.slug}" if base_url else None,
    }


def listed_leagues_query(db: Session):
    """Leagues for lists: without the sales demo pubs (reachable by slug only)."""
    from .league_context import not_demo_league

    return visible_leagues_query(db).filter(not_demo_league())


def list_leagues(db: Session, base_url: str = "") -> dict:
    leagues = listed_leagues_query(db).order_by(League.name).all()
    return {"leagues": [league_summary(league, base_url) for league in leagues]}


def _season_json(season) -> dict:
    return {
        "id": season.id,
        "name": season.name,
        "start_date": season.start_date.isoformat(),
        "end_date": season.end_date.isoformat(),
        "halfway_date": season.halfway_date.isoformat() if season.halfway_date else None,
    }


def league_detail(db: Session, league: League, base_url: str = "") -> dict:
    current = current_season(db, league.id)
    return {
        **league_summary(league, base_url),
        "description": league.description,
        "placement_points": placement_table(league),
        "seasons": [_season_json(season) for season in league_seasons(db, league.id)],
        "current_season": _season_json(current) if current else None,
        "venues": league_venues(db, league.id),
        "calendar_url": f"{base_url}/leagues/{league.slug}/calendar.ics" if base_url else None,
    }


def league_standings(db: Session, league: League, timeframe: str = "season", season: Optional[str] = None,
                     stage: str = STAGE_FULL, venue: Optional[str] = None, limit: int = MAX_LIMIT) -> dict:
    """Team, guest and player tables, as on the league page (same as ``/api/public``)."""
    if season in ("all", "week", "month"):
        timeframe, season = season, None
    window = standings_window(db, league, timeframe or "season", season, stage)
    data = tables_json(league, build_tables(db, league, window, venue=venue))
    limit = max(1, min(int(limit or MAX_LIMIT), MAX_LIMIT))
    for key in ("teams", "guests", "players"):
        data[key] = data[key][:limit]
    return data


# --------------------------------------------------------------------------- #
# Nights
# --------------------------------------------------------------------------- #

def _status(event: Event) -> str:
    if event.status in (STATUS_PLANNED, STATUS_CANCELLED, STATUS_DRAFT):
        return event.status
    return "played" if event.results else "open"


def _night_base(event: Event, base_url: str = "") -> dict:
    timed = has_time(event)
    return {
        "id": event.id,
        "name": event.name,
        "date": event.event_date.date().isoformat(),
        "time": event.event_date.strftime("%H:%M") if timed else None,
        "start": local_iso(event.event_date) if timed else None,
        "venue": event.location,
        "status": _status(event),
        "url": (f"{base_url}/leaderboard/nights/{event.id}" if base_url and _status(event) == "played"
                else None),
    }


def _past_nights_query(db: Session, league: League):
    return (
        db.query(Event)
        .filter(Event.league_id == league.id, Event.results.any(), not_trial_night())
        .filter(published_only())
    )


def _venue_filter(query, venue: Optional[str]):
    if venue:
        from sqlalchemy import func

        query = query.filter(func.lower(func.trim(Event.location)) == venue.strip().lower())
    return query


def list_nights(db: Session, league: League, when: str = "upcoming", venue: Optional[str] = None,
                limit: int = 20, offset: int = 0, base_url: str = "") -> dict:
    if when not in WHEN_VALUES:
        raise ApiError("invalid_when")
    limit = max(1, min(int(limit), MAX_NIGHTS))
    offset = max(0, int(offset))
    nights: List[dict] = []
    if when == "upcoming":
        events = upcoming_nights(db, league.id, venue=venue, limit=limit + offset)[offset:]
        nights = [_night_base(event, base_url) for event in events]
    else:
        query = _venue_filter(_past_nights_query(db, league), venue)
        events = (query.options(selectinload(Event.results).joinedload(EventResult.team))
                  .order_by(Event.event_date.desc(), Event.id.desc())
                  .offset(offset).limit(limit).all())
        for event in events:
            rows = night_rows(event)
            nights.append({
                **_night_base(event, base_url),
                "teams": len(rows),
                "winners": [row["team"] for row in rows if row["placement"] == 1],
            })
    return {"league": league.slug, "when": when, "venue": venue or None, "limit": limit, "offset": offset,
            "nights": nights}


def _visible_night(db: Session, league: League, event_id: int) -> Event:
    event = db.get(Event, event_id, options=[selectinload(Event.results).joinedload(EventResult.team)])
    if event is None or event.league_id != league.id:
        raise ApiError("unknown_night", 404)
    if event.status == STATUS_PLANNED:
        if event.event_date < today_start():
            raise ApiError("unknown_night", 404)
        return event
    played = (
        _past_nights_query(db, league).filter(Event.id == event.id).first() is not None
    )
    if not played:
        raise ApiError("unknown_night", 404)
    return event


def night_detail(db: Session, league: League, event_id: int, base_url: str = "") -> dict:
    event = _visible_night(db, league, event_id)
    data = _night_base(event, base_url)
    if event.status == STATUS_PLANNED:
        data["results"] = []
        return data
    data["results"] = [
        {
            "team_id": row["team_id"],
            "team": row["team"],
            "placement": row["placement"],
            "quiz_points": row["quiz_points"],
            "league_points": row["league_points"],
            "rounds": row["rounds"],
            "tiebreak": row["tiebreak"],
        }
        for row in night_rows(event)
    ]
    return data


# --------------------------------------------------------------------------- #
# Writes (API key with scope; the caller checked the creator's rights)
# --------------------------------------------------------------------------- #

@dataclass
class NightRequest:
    venue: str
    day: date
    start_time: Optional[time]
    name: str
    quizmaster: Optional[str] = None


def night_venue(league: League, venue: Optional[str]) -> str:
    """A pub's league always plays at the pub (as in the season plan form)."""
    if league.pub is not None:
        return league.pub.name
    return " ".join((venue or "").split())[:VENUE_MAX]


def create_night(db: Session, league: League, request: NightRequest, base_url: str = "") -> tuple:
    """Plan one night (caller commits). Returns ``(night_json, created)``.

    An existing night at the venue on that day is returned with ``created=False``
    (409 at the router), so a retried call never plans two nights.
    """
    venue = night_venue(league, request.venue)
    name = " ".join((request.name or "").split())[:NAME_MAX]
    if not venue:
        raise ApiError("missing_venue")
    if not name:
        raise ApiError("missing_name")
    if request.day < localtime.local_today():
        raise ApiError("in_past")
    try:
        check_horizon(request.day)
        result = plan_series(db, league, venue, [request.day], request.start_time or time.min, name,
                             quizmaster=(request.quizmaster or "")[:QUIZMASTER_MAX] or None)
    except ScheduleError as exc:
        raise ApiError(str(exc), 403 if str(exc) == "frozen" else 400) from exc
    if result.created:
        return _night_base(result.created[0], base_url), True
    from .schedule import _night_on  # same lookup plan_series used to skip the day

    existing = _night_on(db, league.id, venue, request.day, include_cancelled=True)
    if existing is None:  # pragma: no cover - plan_series only skips existing nights
        raise ApiError("date_taken", 409)
    return _night_base(existing, base_url), False


def winner_cards_json(cards, base_url: str) -> List[dict]:
    return [
        {
            "prize": card.prize,
            "title": card.title,
            "code": card.code,
            "redeem_url": f"{base_url}/redeem/{card.code}",
            "qr_image_url": f"{base_url}/qr/code/{card.code}",
            "expires_at": card.expires_at.isoformat() if card.expires_at else None,
            "bound_team": card.bound_team.name if card.bound_team is not None else None,
            "uses": card.use_count or 0,
            "max_uses": card.max_uses,
        }
        for card in cards
    ]


def get_league_night(db: Session, league: League, event_id: int) -> Event:
    """Any night of the league (for writes); the rights check decides the rest."""
    event = db.get(Event, event_id)
    if event is None or event.league_id != league.id:
        raise ApiError("unknown_night", 404)
    return event
