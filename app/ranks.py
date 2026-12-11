"""Named ranks: teams climb with the league points of every night they ever played.

Inspired by the gamified ranks other pub quizzes use, but with open thresholds:
the league page lists every rank and the points it needs, the team page shows
how far the next rank is. A league can name its own ranks (``League.rank_tiers``,
e.g. Irish ranks at the Irish Rover); without them the default ranks below
apply, scaled to the league's points for a win.

Points are all-time league points from published nights (the same placement
points the league table uses), so a rank is never lost again.
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional, Sequence

from sqlalchemy.orm import Session

from .models import League
from .quiz_results import league_standings, placement_table

MAX_TIERS = 12
MAX_NAME = 40

# (multiple of the points for a win, English name). Names are msgids, so they
# show in German too; a league's own names are shown as entered.
DEFAULT_TIERS: Sequence[tuple] = (
    (0, "Rookies"),
    (1, "Contenders"),
    (3, "Regulars"),
    (6, "Brainboxes"),
    (10, "Quiz sharks"),
    (15, "Masterminds"),
    (25, "Legends"),
    (40, "Hall of Fame"),
)


class RankTierError(ValueError):
    """A rank list from the form that cannot be used; ``args[0]`` is the message."""


def _number(value: float):
    value = float(value)
    return int(value) if value.is_integer() else round(value, 2)


def default_tiers(league: Optional[League]) -> List[dict]:
    win = float(placement_table(league)[0] or 0) or 10.0
    return [{"min": _number(factor * win), "name": name, "default": True} for factor, name in DEFAULT_TIERS]


def _valid_stored(raw) -> Optional[List[dict]]:
    if not isinstance(raw, list) or not raw:
        return None
    tiers = []
    for entry in raw:
        if not isinstance(entry, dict):
            return None
        name = str(entry.get("name") or "").strip()[:MAX_NAME]
        try:
            minimum = float(entry.get("min"))
        except (TypeError, ValueError):
            return None
        if not name or minimum != minimum or minimum < 0:
            return None
        tiers.append({"min": _number(minimum), "name": name, "default": False})
    tiers.sort(key=lambda tier: tier["min"])
    if tiers[0]["min"] != 0:
        return None
    return tiers


def league_tiers(league: Optional[League]) -> List[dict]:
    """The league's ranks, lowest first; each ``{"min", "name", "default"}``."""
    return _valid_stored(getattr(league, "rank_tiers", None)) or default_tiers(league)


def parse_rank_tiers(text: Optional[str]) -> Optional[List[dict]]:
    """Form text, one rank per line as ``points: name``. Empty = default ranks (None).

    The lowest rank must start at 0 points; thresholds must be different.
    """
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    if not lines:
        return None
    if len(lines) > MAX_TIERS:
        raise RankTierError(f"At most {MAX_TIERS} ranks.")
    tiers = []
    seen = set()
    for line in lines:
        match = re.match(r"^(\d{1,6}(?:[.,]\d{1,2})?)\s*[:=\-]\s*(.+)$", line)
        if not match:
            raise RankTierError(f"Write each rank as \"points: name\", e.g. \"0: Rookies\" (line: {line[:60]}).")
        minimum = float(match.group(1).replace(",", "."))
        name = match.group(2).strip()
        if len(name) > MAX_NAME:
            raise RankTierError(f"Rank names can have at most {MAX_NAME} characters.")
        if minimum in seen:
            raise RankTierError("Two ranks have the same points.")
        seen.add(minimum)
        tiers.append({"min": _number(minimum), "name": name})
    tiers.sort(key=lambda tier: tier["min"])
    if tiers[0]["min"] != 0:
        raise RankTierError("The lowest rank must start at 0 points.")
    return tiers


def tiers_as_text(league: Optional[League]) -> str:
    stored = _valid_stored(getattr(league, "rank_tiers", None))
    return "\n".join(f"{tier['min']}: {tier['name']}" for tier in stored) if stored else ""


def rank_for(points: float, tiers: List[dict]) -> dict:
    """Rank for ``points`` with the next rank and the progress towards it."""
    points = float(points or 0)
    index = 0
    for position, tier in enumerate(tiers):
        if points >= float(tier["min"]):
            index = position
    current = tiers[index]
    following = tiers[index + 1] if index + 1 < len(tiers) else None
    progress = 100
    missing = None
    if following is not None:
        span = float(following["min"]) - float(current["min"])
        progress = int(max(0, min(100, (points - float(current["min"])) * 100 / span))) if span > 0 else 0
        missing = _number(float(following["min"]) - points)
    return {
        "name": current["name"],
        "default": current.get("default", False),
        "level": index + 1,
        "levels": len(tiers),
        "points": _number(points),
        "next": following,
        "missing": missing,
        "progress": progress,
    }


def all_time_points(db: Session, league_id: int) -> Dict[int, float]:
    """All-time league points per team id of the league (published nights)."""
    return {entry["id"]: float(entry["league_points"]) for entry in league_standings(db, league_id)}


def league_ranks(db: Session, league: League) -> Dict[int, dict]:
    """Rank of every team of the league, keyed by team id."""
    tiers = league_tiers(league)
    return {team_id: rank_for(points, tiers) for team_id, points in all_time_points(db, league.id).items()}
