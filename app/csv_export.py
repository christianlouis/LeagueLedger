"""CSV downloads for quizmasters, publicans and admins (issue #225).

Three files, built from the same code as the pages that show the data:

* one quiz night (``night_csv``): the rows of the night page,
* a league's season table (``season_csv``): the table of ``/leagues/<slug>``,
* the player table (``players_csv``): the public player table, so linked
  players appear under their display name, typed names as "Anna M." and
  hidden players are left out exactly like on the public page.

The files open directly in German Excel: UTF-8 with BOM, ``;`` as separator
and a decimal comma. Cells that a spreadsheet would read as a formula are
prefixed with ``'`` (CSV/formula injection, team names are typed by anyone).
"""
from __future__ import annotations

import csv
import io
import re
from typing import Iterable, List, Optional, Sequence

from fastapi.responses import Response
from sqlalchemy.orm import Session

from . import localtime
from .i18n import translate
from .league_tables import build_tables, standings_window
from .models import Event, League, LeagueQuizmaster, User
from .night_report import night_rows
from .quiz_results import STATUS_DRAFT, can_edit_event, can_enter_results, publican_grants
from .seasons import STAGE_FULL

BOM = "﻿"
DELIMITER = ";"
FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
MAX_ROUNDS = 12


# --- permissions -----------------------------------------------------------------

def can_export_league(db: Session, user: Optional[User], league: Optional[League]) -> bool:
    """Admins, quizmasters of the league and publicans of one of its venues/pubs.

    An archived league (``is_active`` off) can still be exported by the same
    people on purpose: the export is how its history is taken along (#299).
    """
    if user is None or league is None:
        return False
    if user.is_admin:
        return True
    if any(grant.league_id == league.id for grant in publican_grants(db, user)):
        return True
    return db.query(LeagueQuizmaster.id).filter(
        LeagueQuizmaster.user_id == user.id, LeagueQuizmaster.league_id == league.id,
    ).first() is not None


def can_export_night(db: Session, user: Optional[User], event: Optional[Event]) -> bool:
    """Admins, the publican of the night's venue and quizmasters of that venue.

    Drafts are only exported for the people who may already see them on the
    night page (those who may edit the night).
    """
    if user is None or event is None:
        return False
    if event.status == STATUS_DRAFT and not can_edit_event(db, user, event):
        return False
    if user.is_admin:
        return True
    return can_enter_results(db, user, event.league_id, event.location or "")


# --- cells and files -------------------------------------------------------------

def safe_cell(value) -> str:
    """Text for one cell: numbers with decimal comma, formulas neutralised."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return f"{value:.2f}".rstrip("0").rstrip(".").replace(".", ",")
    text = str(value)
    if text.startswith(FORMULA_PREFIXES):
        return "'" + text
    return text


def csv_text(header: Sequence, rows: Iterable[Sequence]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=DELIMITER, quoting=csv.QUOTE_MINIMAL, lineterminator="\r\n")
    writer.writerow([safe_cell(cell) for cell in header])
    for row in rows:
        writer.writerow([safe_cell(cell) for cell in row])
    return BOM + buffer.getvalue()


def _slug(value: Optional[str], fallback: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (value or "").lower()).strip("-") or fallback


def league_file_slug(league: Optional[League], league_id: Optional[int] = None) -> str:
    if league is not None and league.slug:
        return _slug(league.slug, f"league-{league.id}")
    return f"league-{league.id if league is not None else league_id}"


def csv_response(content: str, filename: str) -> Response:
    return Response(
        content=content.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


# --- the three exports -----------------------------------------------------------

def _night_round_count(event: Event, rows: List[dict]) -> int:
    saved = max((len(row["rounds"]) for row in rows), default=0)
    if saved:
        return min(saved, MAX_ROUNDS)
    try:
        configured = int(getattr(event.league, "result_rounds", None) or 0)
    except (TypeError, ValueError):
        configured = 0
    return max(0, min(configured, MAX_ROUNDS))


def night_csv(event: Event, lang: str) -> tuple:
    """``(content, filename)`` for one night: place, team, rounds, tiebreak, total, league points."""
    rows = night_rows(event)
    rounds = _night_round_count(event, rows)
    header = [translate("Place", lang), translate("Team", lang)]
    header += [translate("Round %(number)s", lang) % {"number": number} for number in range(1, rounds + 1)]
    header += [translate("Estimate ±", lang), translate("Total", lang), translate("League points", lang)]
    body = []
    for row in rows:
        values = list(row["rounds"][:rounds]) + [None] * (rounds - len(row["rounds"][:rounds]))
        body.append([row["placement"], row["team"], *values, row["tiebreak"], row["quiz_points"],
                     row["league_points"]])
    day = event.event_date.date().isoformat() if event.event_date else localtime.local_today().isoformat()
    filename = f"{league_file_slug(event.league, event.league_id)}-{day}-{_slug(event.location, 'night')}.csv"
    return csv_text(header, body), filename


def _season_tables(db: Session, league: League, season, include_teams: bool, include_players: bool):
    window = standings_window(db, league, "season", season, STAGE_FULL)
    return build_tables(db, league, window, include_teams=include_teams, include_players=include_players)


def _period_part(tables: dict) -> str:
    season = tables["window"].season
    return _slug(season.name, f"season-{season.id}") if season is not None else "all-time"


def season_csv(db: Session, league: League, season, lang: str) -> tuple:
    """``(content, filename)``: the season table of the public league page.

    Same columns as the page; guests (with the league's guest list on) follow
    the ranked teams without a place, marked as guest.
    """
    tables = _season_tables(db, league, season, include_teams=True, include_players=False)
    header = [translate("Place", lang), translate("Team", lang), translate("Nights", lang),
              translate("Wins", lang), translate("Quiz points", lang), translate("League points", lang)]
    body = [[team["rank"], team["name"], team["quiz_nights"], team["wins"], team["quiz_points"],
             team["league_points"]] for team in tables["teams"]]
    guest = translate("Guest", lang)
    body += [[guest, team["name"], team["quiz_nights"], team["wins"], team["quiz_points"],
              team["league_points"]] for team in tables["guests"]]
    filename = f"{league_file_slug(league)}-table-{_period_part(tables)}-{localtime.local_today().isoformat()}.csv"
    return csv_text(header, body), filename


def players_csv(db: Session, league: League, season, lang: str) -> tuple:
    """``(content, filename)``: the public player table (same names, same hidden players)."""
    tables = _season_tables(db, league, season, include_teams=False, include_players=True)
    header = [translate("Place", lang), translate("Player", lang), translate("Teams", lang),
              translate("Nights", lang), translate("Wins", lang), translate("Quiz points", lang),
              translate("League points", lang), translate("Average league points", lang)]
    body = [[player["rank"], player["name"], ", ".join(player["teams"]), player["quiz_nights"], player["wins"],
             player["quiz_points"], player["league_points"], player["average"]] for player in tables["players"]]
    filename = f"{league_file_slug(league)}-players-{_period_part(tables)}-{localtime.local_today().isoformat()}.csv"
    return csv_text(header, body), filename
