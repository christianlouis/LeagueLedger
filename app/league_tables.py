"""One place that builds a league's tables (teams and players) for a period.

Used by the leaderboard page, the public JSON API and the embeddable widget,
so all three always show the same numbers.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy.orm import Session

from .models import League
from .players import player_standings
from .quiz_results import league_standings, league_venues, placement_table, timeframe_cutoff
from .seasons import STAGE_FULL, STAGE_HALFWAY, StandingsWindow, league_seasons, resolve_season, season_window

TIMEFRAMES = ("season", "all", "month", "week")


def standings_window(db: Session, league: League, timeframe: str = "season", season=None,
                     stage: str = STAGE_FULL) -> StandingsWindow:
    """Period for the tables. ``timeframe`` "season" uses ``season`` (id/"current")."""
    if timeframe in ("week", "month"):
        return StandingsWindow(cutoff=timeframe_cutoff(timeframe))
    if timeframe == "all":
        return StandingsWindow()
    selected = resolve_season(db, league.id, season)
    return season_window(selected, stage)


def guest_list_on(league: Optional[League]) -> bool:
    minimum = getattr(league, "guest_min_nights", None)
    return bool(minimum and minimum >= 2)


def all_time_record(db: Session, league: League) -> dict:
    """team id -> (nights, wins) over the whole league history, for the guest list."""
    return {entry["id"]: (entry["quiz_nights"], entry["wins"]) for entry in league_standings(db, league.id)}


def split_guests(league: Optional[League], teams: list, record: Optional[dict] = None) -> tuple:
    """``(regulars, guests)``: with the league's guest list on, teams with fewer
    nights than ``guest_min_nights`` and no win move to the guests, without a
    rank. Regulars are ranked again from 1 (ties share a rank, as before).

    ``record`` (from ``all_time_record``) decides by the team's whole history, so
    regulars don't become guests at the start of every season; without it the
    nights of ``teams`` count. Teams that only have QR points (no night) count as
    guests too.
    """
    if not guest_list_on(league):
        return teams, []
    minimum = league.guest_min_nights
    regulars, guests = [], []
    for entry in teams:
        nights, wins = (record or {}).get(entry["id"], (entry["quiz_nights"], entry["wins"]))
        (guests if nights < minimum and not wins else regulars).append(entry)
    previous_rank, previous_old = 0, None
    for index, entry in enumerate(regulars, start=1):
        if entry["rank"] != previous_old:
            previous_rank, previous_old = index, entry["rank"]
        entry["rank"] = previous_rank
    for entry in guests:
        entry["rank"] = None
    return regulars, guests


def build_tables(db: Session, league: League, window: StandingsWindow, venue: Optional[str] = None,
                 include_teams: bool = True, include_players: bool = True) -> dict:
    venues = league_venues(db, league.id)
    selected_venue = venue if venue and venue in venues else None
    teams = (
        league_standings(db, league.id, cutoff=window.cutoff, until=window.until, venue=selected_venue)
        if include_teams else []
    )
    record = all_time_record(db, league) if include_teams and guest_list_on(league) else None
    teams, guests = split_guests(league, teams, record)
    players = (
        player_standings(db, league.id, cutoff=window.cutoff, until=window.until, venue=selected_venue)
        if include_players else []
    )
    return {
        "teams": teams,
        "guests": guests,
        "players": players,
        "venues": venues,
        "selected_venue": selected_venue,
        "placement_table": placement_table(league),
        "seasons": league_seasons(db, league.id),
        "window": window,
    }


def window_json(window: StandingsWindow) -> dict:
    season = window.season
    return {
        "season": None if season is None else {
            "id": season.id,
            "name": season.name,
            "start_date": season.start_date.isoformat(),
            "end_date": season.end_date.isoformat(),
            "halfway_date": (season.halfway_date.isoformat() if season.halfway_date else None),
        },
        "stage": window.stage if season is not None else None,
        "from": window.cutoff.date().isoformat() if window.cutoff else None,
        "to": window.label_end.isoformat() if window.label_end else None,
        "is_halfway": season is not None and window.stage == STAGE_HALFWAY,
    }


def tables_json(league: League, tables: dict) -> dict:
    def team_row(entry):
        return {key: entry[key] for key in
                ("rank", "id", "name", "league_points", "quiz_points", "wins", "quiz_nights", "qr_points")}

    def player_row(entry):
        return {key: entry[key] for key in
                ("rank", "name", "league_points", "quiz_points", "wins", "quiz_nights", "average", "teams")}

    return {
        "league": {"name": league.name, "slug": league.slug},
        **window_json(tables["window"]),
        "venue": tables["selected_venue"],
        "placement_points": tables["placement_table"],
        "generated_at": datetime.now().replace(microsecond=0).isoformat(),
        "teams": [team_row(entry) for entry in tables["teams"]],
        "guests": [team_row(entry) for entry in tables.get("guests", [])],
        "players": [player_row(entry) for entry in tables["players"]],
    }
