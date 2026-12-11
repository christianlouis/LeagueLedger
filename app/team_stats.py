"""What the public team page shows, computed from booked quiz results only.

Every number here comes from published quiz nights (``EventResult``) of the
team's league: season place and league points from the same
``league_standings`` the league table uses, and one row per night with
placement, round totals and the players of that night. Nothing is invented;
a team without results gets empty values, which the page shows as such.
"""
from __future__ import annotations

from typing import List, Optional

from sqlalchemy.orm import Session, selectinload

from .badges import team_badges
from .league_tables import split_guests
from .models import Event, EventResult, Team
from .night_report import night_rows
from .players import _player_hidden, public_player_name
from .quiz_results import league_standings, published_only
from .ranks import league_tiers, rank_for
from .seasons import current_season, season_window
from .winner_cards import estimate_card_nights


def _number(value) -> Optional[float]:
    if value is None:
        return None
    value = float(value)
    return int(value) if value.is_integer() else round(value, 2)


def _night_players(event: Event, team_id: int) -> List[str]:
    """Players of ``team_id`` that night, with the same privacy rule as the player table."""
    names = []
    for player in event.players:
        if player.team_id != team_id or _player_hidden(player.user):
            continue
        name = player.user.display_name if player.user is not None else public_player_name(player.name)
        if name not in names:
            names.append(name)
    return names


def team_nights(db: Session, team: Team) -> List[dict]:
    """Every published night the team has a result for, newest first."""
    events = (
        db.query(Event)
        .join(EventResult, EventResult.event_id == Event.id)
        .filter(EventResult.team_id == team.id, Event.league_id == team.league_id)
        .filter(published_only())
        .options(selectinload(Event.results).joinedload(EventResult.team), selectinload(Event.players))
        .order_by(Event.event_date.desc(), Event.id.desc())
        .all()
    )
    nights = []
    for event in events:
        rows = night_rows(event)
        row = next((entry for entry in rows if entry["team_id"] == team.id), None)
        if row is None:  # pragma: no cover - the join guarantees a result
            continue
        nights.append({
            "event": event,
            "date": event.event_date,
            "venue": event.location,
            "placement": row["placement"],
            "teams": len(rows),
            "quiz_points": row["quiz_points"],
            "league_points": row["league_points"],
            "rounds": row["rounds"],
            "players": _night_players(event, team.id),
            "quiz_set": event.quiz_set,
            "field": rows,
        })
    return nights


def team_overview(db: Session, team: Team) -> dict:
    """Season standing, all nights and highlights for the team page."""
    season = current_season(db, team.league_id) if team.league_id else None
    window = season_window(season)
    standing = None
    table_size = 0
    is_guest = False
    rank = None
    if team.league_id:
        table = league_standings(db, team.league_id, cutoff=window.cutoff, until=window.until)
        history = league_standings(db, team.league_id)
        record = {entry["id"]: (entry["quiz_nights"], entry["wins"]) for entry in history}
        regulars, guests = split_guests(team.league, table, record)
        table_size = len(regulars)
        standing = next((entry for entry in regulars if entry["id"] == team.id), None)
        is_guest = any(entry["id"] == team.id for entry in guests)
        all_time = next((entry for entry in history if entry["id"] == team.id), None)
        rank = rank_for(all_time["league_points"] if all_time else 0, league_tiers(team.league))

    nights = team_nights(db, team)
    season_nights = [
        night for night in nights
        if window.cutoff is None or (night["date"] >= window.cutoff and (window.until is None or night["date"] < window.until))
    ]

    best_round = None
    for night in nights:
        for number, value in enumerate(night["rounds"], start=1):
            if value is None:
                continue
            if best_round is None or value > best_round["points"]:
                best_round = {"points": value, "round": number, "night": night}

    best_night = min(nights, key=lambda night: (night["placement"], -night["date"].timestamp()), default=None)
    played = len(nights)
    average = _number(sum(float(night["quiz_points"] or 0) for night in nights) / played) if played else None

    return {
        "season": season,
        "standing": standing if standing and standing["quiz_nights"] else None,
        "table_size": table_size,
        "nights": nights,
        "season_nights": season_nights,
        "rounds": max((len(night["rounds"]) for night in nights), default=0),
        "best_round": best_round,
        "best_night": best_night,
        "last_night": nights[0] if nights else None,
        "average_quiz_points": average,
        "wins": sum(1 for night in nights if night["placement"] == 1),
        "is_guest": is_guest,
        "rank": rank,
        "tiers": league_tiers(team.league) if team.league_id else [],
        "badges": team_badges(nights, team.id, estimate_card_nights(db, team.id)),
        "quiz_sets": sorted({night["quiz_set"] for night in nights if night["quiz_set"]}, key=_set_sort_key),
    }


def _set_sort_key(value: str):
    """Numeric sets in number order ("9" before "117"), named sets after them."""
    return (0, int(value), "") if value.isdigit() else (1, 0, value.casefold())
