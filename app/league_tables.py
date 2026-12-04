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


def build_tables(db: Session, league: League, window: StandingsWindow, venue: Optional[str] = None,
                 include_teams: bool = True, include_players: bool = True) -> dict:
    venues = league_venues(db, league.id)
    selected_venue = venue if venue and venue in venues else None
    teams = (
        league_standings(db, league.id, cutoff=window.cutoff, until=window.until, venue=selected_venue)
        if include_teams else []
    )
    players = (
        player_standings(db, league.id, cutoff=window.cutoff, until=window.until, venue=selected_venue)
        if include_players else []
    )
    return {
        "teams": teams,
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
        "players": [player_row(entry) for entry in tables["players"]],
    }
