"""League seasons: which quiz nights count for "Season 2027" or its halfway table."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import List, Optional

from sqlalchemy.orm import Session

from . import localtime
from .models import Season

STAGE_FULL = "full"
STAGE_HALFWAY = "halfway"
STAGES = (STAGE_FULL, STAGE_HALFWAY)


class SeasonValidationError(ValueError):
    """Raised when season dates do not make sense."""


@dataclass
class StandingsWindow:
    """Date range for standings: ``cutoff`` inclusive, ``until`` exclusive (None = open)."""
    cutoff: Optional[datetime] = None
    until: Optional[datetime] = None
    season: Optional[Season] = None
    stage: str = STAGE_FULL

    @property
    def label_end(self) -> Optional[date]:
        return (self.until - timedelta(days=1)).date() if self.until else None


def default_halfway(start: date, end: date) -> date:
    """End of the month closest to the season's midpoint.

    A calendar-year season (1 Jan - 31 Dec) gives 30 June, so the halfway
    table covers every quiz up to and including the last one in June.
    """
    midpoint = start + timedelta(days=(end - start).days // 2)
    if midpoint.day < 15:
        candidate = midpoint.replace(day=1) - timedelta(days=1)
    else:
        next_month = (midpoint.replace(day=28) + timedelta(days=4)).replace(day=1)
        candidate = next_month - timedelta(days=1)
    return min(max(candidate, start), end)


def halfway_date(season: Season) -> date:
    return season.halfway_date or default_halfway(season.start_date, season.end_date)


def validate_season(name: str, start: Optional[date], end: Optional[date], halfway: Optional[date]) -> None:
    if not name or len(name.strip()) < 2:
        raise SeasonValidationError("name")
    if start is None or end is None:
        raise SeasonValidationError("dates")
    if end < start:
        raise SeasonValidationError("end_before_start")
    if (end - start).days > 3 * 366:
        raise SeasonValidationError("too_long")
    if halfway is not None and not (start <= halfway <= end):
        raise SeasonValidationError("halfway_outside")


def league_seasons(db: Session, league_id: int) -> List[Season]:
    return (
        db.query(Season)
        .filter(Season.league_id == league_id)
        .order_by(Season.start_date.desc(), Season.id.desc())
        .all()
    )


def current_season(db: Session, league_id: int, today: Optional[date] = None) -> Optional[Season]:
    """The season running ``today``; else the latest one that has started; else the next one."""
    today = today or localtime.local_today()
    seasons = league_seasons(db, league_id)
    for season in seasons:
        if season.start_date <= today <= season.end_date:
            return season
    started = [season for season in seasons if season.start_date <= today]
    if started:
        return started[0]
    return seasons[-1] if seasons else None


def resolve_season(db: Session, league_id: int, value) -> Optional[Season]:
    """``value`` is a season id, "current"/empty (current season) or "all" (None)."""
    if value in (None, "", "current"):
        return current_season(db, league_id)
    if value == "all":
        return None
    try:
        season_id = int(value)
    except (TypeError, ValueError):
        return current_season(db, league_id)
    season = db.get(Season, season_id)
    if season is None or season.league_id != league_id:
        return current_season(db, league_id)
    return season


def season_window(season: Optional[Season], stage: str = STAGE_FULL) -> StandingsWindow:
    if season is None:
        return StandingsWindow()
    stage = stage if stage in STAGES else STAGE_FULL
    end = halfway_date(season) if stage == STAGE_HALFWAY else season.end_date
    return StandingsWindow(
        cutoff=datetime.combine(season.start_date, time.min),
        until=datetime.combine(end + timedelta(days=1), time.min),
        season=season,
        stage=stage,
    )
