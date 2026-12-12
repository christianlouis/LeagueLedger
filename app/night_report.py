"""One quiz night as a page: placements, rounds, table movement and a share text.

Used by the public night page (/leaderboard/nights/<id>). The share text is
what the organiser pastes into the pub's WhatsApp group after the quiz.
"""
from __future__ import annotations

from datetime import datetime, time
from typing import List, Optional

from sqlalchemy.orm import Session

from .models import Event, VenueBrand
from .quiz_results import event_placements, league_standings, normalize_venue
from .seasons import current_season

SHARE_TOP = 3


def _number(value) -> Optional[float]:
    if value is None:
        return None
    value = float(value)
    return int(value) if value.is_integer() else round(value, 2)


def night_rows(event: Event) -> List[dict]:
    rows = []
    for result, placement, league_points in event_placements(event):
        rows.append({
            "team_id": result.team_id,
            "team": result.team.name if result.team else "?",
            "placement": placement,
            "quiz_points": _number(result.points),
            "league_points": _number(league_points),
            "rounds": [_number(value) for value in (result.round_scores or [])],
            "tiebreak": _number(result.tiebreak),
        })
    rows.sort(key=lambda row: (row["placement"], row["team"].casefold()))
    return rows


def _mean(values: List[float]) -> Optional[float]:
    return _number(sum(values) / len(values)) if values else None


def round_comparison(rows: List[dict], rounds: int) -> Optional[dict]:
    """Average per round over all teams and each team's difference to it (#228).

    Only team totals are used (public data, no players). A team without a
    value for a round is left out of that round's average and gets no
    difference there. ``None`` when the night has no round scores at all.
    Adds ``round_diffs`` (one entry per round, ``None`` if unknown) and
    ``points_diff`` to every row.
    """
    if rounds <= 0:
        return None
    averages = []
    for index in range(rounds):
        values = [row["rounds"][index] for row in rows
                  if index < len(row["rounds"]) and row["rounds"][index] is not None]
        averages.append(_mean(values))
    with_rounds = [row for row in rows if any(value is not None for value in row["rounds"])]
    average_points = _mean([row["quiz_points"] for row in with_rounds if row["quiz_points"] is not None])
    counted = {id(row) for row in with_rounds}
    for row in rows:
        diffs = []
        for index in range(rounds):
            value = row["rounds"][index] if index < len(row["rounds"]) else None
            average = averages[index]
            diffs.append(None if value is None or average is None else _number(value - average))
        row["round_diffs"] = diffs
        row["points_diff"] = (_number(row["quiz_points"] - average_points)
                              if id(row) in counted and average_points is not None else None)
    return {"rounds": averages, "points": average_points, "teams": len(with_rounds)}


def table_movement(db: Session, event: Event) -> dict:
    """Season table position per team before and after this night."""
    night_date = event.event_date.date()
    season = current_season(db, event.league_id, today=night_date)
    if season is not None and not (season.start_date <= night_date <= season.end_date):
        # Outside every season: compare against the all-time table, unlabelled.
        season = None
    cutoff = datetime.combine(season.start_date, time.min) if season else None
    before = {entry["id"]: entry["rank"] for entry in
              league_standings(db, event.league_id, cutoff=cutoff, around_event=event, include_event=False)}
    after_entries = league_standings(db, event.league_id, cutoff=cutoff, around_event=event, include_event=True)
    movement = {}
    for entry in after_entries:
        old = before.get(entry["id"])
        movement[entry["id"]] = {"rank": entry["rank"], "change": (old - entry["rank"]) if old else None,
                                 "league_points": entry["league_points"]}
    return {"season": season, "teams": movement}


def share_text(event: Event, rows: List[dict], table_url: str, lang: str = "de") -> str:
    """Short result for the pub's WhatsApp group: date, quizmaster, top 3, link."""
    date = event.event_date.strftime("%d.%m.%Y")
    title = f"{event.name}{' @ ' + event.location if event.location else ''}"
    if lang == "en":
        head = f"{title}, {date}" + (f" with {event.quizmaster_name}" if event.quizmaster_name else "")
        points, table = "points", "Results & table"
    else:
        head = f"{title}, {date}" + (f" mit {event.quizmaster_name}" if event.quizmaster_name else "")
        points, table = "Punkte", "Ergebnisse & Tabelle"
    medals = {1: "🥇", 2: "🥈", 3: "🥉"}
    lines = [f"🍀 {head}"]
    for row in rows:
        if row["placement"] > SHARE_TOP:
            break
        lines.append(f"{medals.get(row['placement'], str(row['placement']) + '.')} {row['team']} ({row['quiz_points']} {points})")
    lines.append(f"{table}: {table_url}")
    return "\n".join(lines)


def venue_brand(db: Session, league_id: int, venue: Optional[str]) -> Optional[VenueBrand]:
    """The brand row of a venue, matched like the venue rights (``normalize_venue``).

    ``logo_png`` is deferred, so only the matched row's logo is ever loaded.
    """
    key = normalize_venue(venue)
    if not key:
        return None
    for brand in db.query(VenueBrand).filter(VenueBrand.league_id == league_id).all():
        if normalize_venue(brand.venue) == key:
            return brand
    return None


def night_card(event: Event, rows: List[dict], host: Optional[str] = None):
    """What the share image shows: venue, date, quizmaster, league, top 3 (ties included)."""
    from .share_image import NightCard, winners_from_rows
    return NightCard(
        venue=event.location or event.name,
        date_label=event.event_date.strftime("%d.%m.%Y"),
        quizmaster=event.quizmaster_name,
        league=event.league.name if event.league else None,
        winners=winners_from_rows(rows),
        footer_url=host,
    )


def share_filename(event: Event, fmt: str) -> str:
    import re
    venue = re.sub(r"[^a-z0-9]+", "-", (event.location or event.name or "quiz").lower()).strip("-") or "quiz"
    return f"sieger-{venue}-{event.event_date.strftime('%Y-%m-%d')}-{fmt}.png"
