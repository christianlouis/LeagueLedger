"""Operations of the public API v1 and the MCP server (#177, #178).

The REST routes (``app.views.api_v1``) and the MCP tools (``app.mcp_server``)
are thin wrappers around these functions, so both share one set of rules:

* Without a token only what the website shows anonymously is returned:
  active leagues (no pub-group leagues), published nights with results,
  planned nights, team tables, public team pages. Player names follow the
  privacy rules of the public player table (``app.players``); e-mail
  addresses, accounts and hidden players never appear.
* Draft and cancelled nights are visible only to a token whose user may
  enter or correct results at that venue (``can_enter_results`` /
  ``can_edit_event``), exactly like the quizmaster pages.
* Write operations need the ``write`` scope *and* the user's role for that
  league and venue. A token pinned to a league cannot read or write another
  league at all.

Every function raises ``ApiError`` with an HTTP status and a short error code.
"""
from __future__ import annotations

from datetime import date, datetime, time
from typing import List, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session, selectinload

from .api_tokens import Principal
from .league_tables import build_tables, standings_window, tables_json
from .models import Event, EventResult, League, Team
from .night_report import night_rows
from .quiz_results import (
    STATUS_CANCELLED,
    STATUS_DRAFT,
    STATUS_PLANNED,
    STATUS_PUBLISHED,
    can_edit_event,
    can_enter_results,
    is_trial_night,
    league_venues,
    not_trial_night,
    placement_table,
    published_only,
)
from .seasons import STAGE_FULL, STAGES, current_season, league_seasons

API_VERSION = "1"
MAX_LIMIT = 200
DEFAULT_NIGHTS_LIMIT = 50
NIGHT_STATUSES = (STATUS_PUBLISHED, STATUS_PLANNED, STATUS_DRAFT, STATUS_CANCELLED)
MANAGER_STATUSES = (STATUS_DRAFT, STATUS_CANCELLED)


class ApiError(Exception):
    def __init__(self, status: int, code: str, detail=None):
        super().__init__(code)
        self.status = status
        self.code = code
        self.detail = detail

    def body(self) -> dict:
        body = {"error": self.code}
        if self.detail is not None:
            body["detail"] = self.detail
        return body


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

def _number(value):
    if value is None:
        return None
    value = float(value)
    return int(value) if value.is_integer() else round(value, 2)


def _clamp(limit: Optional[int], default: int) -> int:
    try:
        limit = int(limit if limit is not None else default)
    except (TypeError, ValueError):
        raise ApiError(422, "invalid_limit") from None
    return max(1, min(limit, MAX_LIMIT))


def _public_league_query(db: Session):
    return db.query(League).filter(League.is_active == True, League.pub_group_id.is_(None))  # noqa: E712


def get_league(db: Session, principal: Principal, slug: str) -> League:
    league = _public_league_query(db).filter(League.slug == (slug or "").strip().lower()).first()
    if league is None:
        raise ApiError(404, "unknown_league")
    if not principal.allows_league(league.id):
        raise ApiError(403, "league_not_in_token_scope")
    return league


def _require_write(principal: Principal) -> None:
    if not principal.authenticated:
        raise ApiError(401, "authentication_required")
    if not principal.can_write:
        raise ApiError(403, "insufficient_scope", "This token has no write scope.")


def can_see_unpublished(db: Session, principal: Principal, event: Event) -> bool:
    """Drafts, cancelled nights and trial nights: only for people who run that venue's nights."""
    user = principal.user
    if user is None or not principal.allows_league(event.league_id):
        return False
    return can_edit_event(db, user, event) or can_enter_results(db, user, event.league_id, event.location or "")


def _is_public_night(event: Event) -> bool:
    if is_trial_night(event):
        return False
    if event.status in (STATUS_PUBLISHED, None):
        return bool(event.results)
    return event.status == STATUS_PLANNED


def league_json(league: League, base_url: str) -> dict:
    pub = league.pub
    return {
        "slug": league.slug,
        "name": league.name,
        "description": league.description,
        "pub": {"name": pub.name, "slug": pub.slug} if pub is not None and pub.is_active else None,
        "url": f"{base_url}/leagues/{league.slug}",
    }


def night_json(event: Event, base_url: str, with_results: bool = True) -> dict:
    data = {
        "id": event.id,
        "name": event.name,
        "status": event.status or STATUS_PUBLISHED,
        "date": event.event_date.date().isoformat() if event.event_date else None,
        "time": (event.event_date.strftime("%H:%M")
                 if event.event_date and event.event_date.time() != time.min else None),
        "venue": event.location,
        "league": event.league.slug if event.league else None,
        "quiz_set": event.quiz_set,
    }
    if event.status in (STATUS_PUBLISHED, None):
        data["url"] = f"{base_url}/leaderboard/nights/{event.id}"
    if with_results:
        data["results"] = [
            {
                "placement": row["placement"],
                "team": {"id": row["team_id"], "name": row["team"]},
                "quiz_points": row["quiz_points"],
                "league_points": row["league_points"],
                "rounds": row["rounds"],
                "tiebreak": row["tiebreak"],
            }
            for row in night_rows(event)
        ]
    return data


# --------------------------------------------------------------------------- #
# Read
# --------------------------------------------------------------------------- #

def whoami(principal: Principal) -> dict:
    if not principal.authenticated:
        raise ApiError(401, "authentication_required")
    token = principal.token
    return {
        "user": {"id": principal.user.id, "name": principal.user.display_name},
        "token": {
            "name": token.name,
            "prefix": token.token_prefix,
            "scopes": sorted(principal.scopes),
            "league": token.league.slug if token.league_id and token.league else None,
            "expires_at": token.expires_at.isoformat() if token.expires_at else None,
        },
    }


def list_leagues(db: Session, principal: Principal, base_url: str) -> List[dict]:
    query = _public_league_query(db)
    if principal.league_id is not None:
        query = query.filter(League.id == principal.league_id)
    return [league_json(league, base_url) for league in query.order_by(League.name).all()]


def season_json(season) -> dict:
    return {
        "id": season.id,
        "name": season.name,
        "start_date": season.start_date.isoformat(),
        "end_date": season.end_date.isoformat(),
        "halfway_date": season.halfway_date.isoformat() if season.halfway_date else None,
    }


def league_detail(db: Session, principal: Principal, slug: str, base_url: str) -> dict:
    league = get_league(db, principal, slug)
    data = league_json(league, base_url)
    current = current_season(db, league.id)
    data.update({
        "placement_points": [_number(value) for value in placement_table(league)],
        "venues": league_venues(db, league.id),
        "seasons": [season_json(season) for season in league_seasons(db, league.id)],
        "current_season": current.name if current else None,
        "calendar_url": f"{base_url}/leagues/{league.slug}/calendar.ics",
    })
    return data


def list_seasons(db: Session, principal: Principal, slug: str) -> List[dict]:
    league = get_league(db, principal, slug)
    return [season_json(season) for season in league_seasons(db, league.id)]


def standings(db: Session, principal: Principal, slug: str, season: Optional[str] = None,
              timeframe: Optional[str] = None, stage: str = STAGE_FULL, venue: Optional[str] = None,
              limit: Optional[int] = None) -> dict:
    """The league table (teams and players) exactly as the public page and ``/api/public`` show it."""
    league = get_league(db, principal, slug)
    if stage not in STAGES:
        raise ApiError(422, "invalid_stage")
    if timeframe not in (None, "season", "week", "month", "all"):
        raise ApiError(422, "invalid_timeframe")
    if season in ("all", "week", "month"):
        timeframe, season = season, None
    limit = _clamp(limit, MAX_LIMIT)
    window = standings_window(db, league, timeframe or "season", season, stage)
    data = tables_json(league, build_tables(db, league, window, venue=venue))
    data["teams"] = data["teams"][:limit]
    data["guests"] = data["guests"][:limit]
    data["players"] = data["players"][:limit]
    return data


def _parse_day(value, code: str) -> Optional[date]:
    if value in (None, ""):
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        raise ApiError(422, code) from None


def list_nights(db: Session, principal: Principal, slug: str, base_url: str, status: str = STATUS_PUBLISHED,
                since=None, until=None, limit: Optional[int] = None, offset: int = 0,
                with_results: bool = False) -> dict:
    """Quiz nights of a league, newest first (planned nights soonest first)."""
    league = get_league(db, principal, slug)
    if status not in NIGHT_STATUSES:
        raise ApiError(422, "invalid_status")
    if status in MANAGER_STATUSES and not principal.authenticated:
        raise ApiError(401, "authentication_required")
    limit = _clamp(limit, DEFAULT_NIGHTS_LIMIT)
    try:
        offset = max(0, int(offset or 0))
    except (TypeError, ValueError):
        raise ApiError(422, "invalid_offset") from None
    start, end = _parse_day(since, "invalid_since"), _parse_day(until, "invalid_until")
    query = db.query(Event).filter(Event.league_id == league.id).options(
        selectinload(Event.results).joinedload(EventResult.team))
    if status == STATUS_PUBLISHED:
        query = query.filter(published_only(), Event.results.any(), not_trial_night())
    else:
        query = query.filter(Event.status == status)
        if status == STATUS_PLANNED:
            query = query.filter(not_trial_night())
    if start:
        query = query.filter(Event.event_date >= datetime.combine(start, time.min))
    if end:
        query = query.filter(Event.event_date <= datetime.combine(end, time.max))
    if status == STATUS_PLANNED:
        query = query.order_by(Event.event_date, Event.id)
    else:
        query = query.order_by(Event.event_date.desc(), Event.id.desc())
    if status in MANAGER_STATUSES:
        # Few rows per league; the role check is per venue, so filter in Python.
        events = [event for event in query.all() if can_see_unpublished(db, principal, event)]
        total = len(events)
        events = events[offset:offset + limit]
    else:
        total = query.count()
        events = query.offset(offset).limit(limit).all()
    return {
        "league": league.slug,
        "status": status,
        "total": total,
        "limit": limit,
        "offset": offset,
        "nights": [night_json(event, base_url, with_results=with_results and status != STATUS_PLANNED)
                   for event in events],
    }


def get_night(db: Session, principal: Principal, night_id: int) -> Event:
    event = db.get(Event, night_id)
    if event is None or event.league is None or not event.league.is_active or event.league.pub_group_id:
        raise ApiError(404, "unknown_night")
    if not principal.allows_league(event.league_id):
        raise ApiError(403, "league_not_in_token_scope")
    if not _is_public_night(event) and not can_see_unpublished(db, principal, event):
        # 404, not 403: a draft's existence is not public either.
        raise ApiError(404, "unknown_night")
    return event


def night_detail(db: Session, principal: Principal, night_id: int, base_url: str) -> dict:
    event = get_night(db, principal, night_id)
    return night_json(event, base_url, with_results=event.status != STATUS_PLANNED)


def list_teams(db: Session, principal: Principal, slug: str, base_url: str) -> dict:
    league = get_league(db, principal, slug)
    teams = (db.query(Team).filter(Team.league_id == league.id, Team.is_active == True)  # noqa: E712
             .order_by(func.lower(Team.name)).all())
    return {"league": league.slug,
            "teams": [{"id": team.id, "name": team.name, "logo_url": team.logo_url,
                       "url": f"{base_url}/teams/{team.id}"} for team in teams]}


def team_detail(db: Session, principal: Principal, team_id: int, base_url: str, nights_limit: int = 20) -> dict:
    """What the public team page shows: standing, record and recent nights (no members, no players)."""
    from .team_stats import team_overview

    team = db.get(Team, team_id)
    if (team is None or not team.is_active or team.league is None or not team.league.is_active
            or team.league.pub_group_id):
        raise ApiError(404, "unknown_team")
    if not principal.allows_league(team.league_id):
        raise ApiError(403, "league_not_in_token_scope")
    overview = team_overview(db, team)
    standing = overview["standing"]
    rank = overview["rank"]
    return {
        "id": team.id,
        "name": team.name,
        "description": team.description,
        "logo_url": team.logo_url,
        "league": {"slug": team.league.slug, "name": team.league.name},
        "url": f"{base_url}/teams/{team.id}",
        "season": overview["season"].name if overview["season"] else None,
        "standing": None if not standing else {
            "rank": standing["rank"],
            "of": overview["table_size"],
            "league_points": _number(standing["league_points"]),
            "quiz_points": _number(standing["quiz_points"]),
            "wins": standing["wins"],
            "quiz_nights": standing["quiz_nights"],
        },
        "is_guest": overview["is_guest"],
        "rank_title": rank["name"] if rank and rank.get("name") else None,
        "record": {
            "quiz_nights": len(overview["nights"]),
            "wins": overview["wins"],
            "average_quiz_points": overview["average_quiz_points"],
            "best_placement": overview["best_night"]["placement"] if overview["best_night"] else None,
            "quiz_sets": overview["quiz_sets"],
        },
        "recent_nights": [
            {
                "id": night["event"].id,
                "date": night["date"].date().isoformat(),
                "venue": night["venue"],
                "placement": night["placement"],
                "teams": night["teams"],
                "quiz_points": night["quiz_points"],
                "league_points": night["league_points"],
            }
            for night in overview["nights"][:max(1, min(int(nights_limit or 20), MAX_LIMIT))]
        ],
    }


# --------------------------------------------------------------------------- #
# Write
# --------------------------------------------------------------------------- #

def create_night(db: Session, principal: Principal, slug: str, base_url: str, venue: str, day,
                 start_time: Optional[str] = None, name: Optional[str] = None,
                 quizmaster: Optional[str] = None) -> dict:
    """Announce a quiz night (status "planned", no results) like the season plan does (commits)."""
    from .schedule import DEFAULT_START_TIME, ScheduleError, check_horizon, plan_series

    _require_write(principal)
    league = get_league(db, principal, slug)
    venue = " ".join((venue or "").split())
    if not venue:
        raise ApiError(422, "missing_venue")
    if not can_enter_results(db, principal.user, league.id, venue):
        raise ApiError(403, "forbidden", "Your account may not plan nights at this venue.")
    day = _parse_day(day, "invalid_date")
    if day is None:
        raise ApiError(422, "invalid_date")
    if day < date.today():
        raise ApiError(422, "date_in_past")
    try:
        check_horizon(day)
    except ScheduleError:
        raise ApiError(422, "date_too_far") from None
    if start_time:
        try:
            when = time.fromisoformat(str(start_time)[:5])
        except ValueError:
            raise ApiError(422, "invalid_time") from None
    else:
        when = DEFAULT_START_TIME
    try:
        result = plan_series(db, league, venue, [day], when, name or "Pub Quiz", quizmaster=quizmaster)
    except ScheduleError as exc:
        db.rollback()
        raise ApiError(403 if str(exc) == "frozen" else 422, str(exc)) from None
    if not result.created:
        db.rollback()
        raise ApiError(409, "night_exists", "There already is a night at this venue on this day.")
    db.commit()
    event = result.created[0]
    db.refresh(event)
    return night_json(event, base_url, with_results=False)


def winner_cards(db: Session, principal: Principal, night_id: int, base_url: str) -> dict:
    """The night's winner cards (QR codes for 1st-3rd place and the estimate question), created on first use."""
    from .winner_cards import can_print_winner_cards, ensure_winner_cards

    _require_write(principal)
    event = get_night(db, principal, night_id)
    if not can_print_winner_cards(db, principal.user, event):
        raise ApiError(403, "forbidden", "Your account may not print cards for this night.")
    cards = ensure_winner_cards(db, event)
    return {
        "night": event.id,
        "print_url": f"{base_url}/quizmaster/events/{event.id}/winner-cards",
        "cards": [
            {
                "prize": card.prize,
                "title": card.title,
                "code": card.code,
                "redeem_url": f"{base_url}/redeem/{card.code}",
                "qr_image_url": f"{base_url}/qr/code/{card.code}",
                "expires_at": card.expires_at.isoformat() if card.expires_at else None,
                "bound_team": ({"id": card.bound_team.id, "name": card.bound_team.name}
                               if card.bound_team is not None else None),
            }
            for card in cards
        ],
    }
