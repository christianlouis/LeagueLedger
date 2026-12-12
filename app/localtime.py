"""The one clock for "now" and "today" at the pub (#299).

Quiz nights are stored as naive wall-clock times of the venue. The server
usually runs in UTC, so "today" must not come from the process clock: after
midnight in Hamburg it is still yesterday in UTC. Everything that asks what
day or time it is at the pub goes through this module; the zone is
``TZ_LOCAL`` (default Europe/Berlin).
"""
from __future__ import annotations

import os
from datetime import date, datetime, time, timezone

DEFAULT_ZONE = "Europe/Berlin"


def zone_name() -> str:
    """The configured zone name; an unknown name falls back to Europe/Berlin."""
    name = (os.getenv("TZ_LOCAL") or "").strip() or DEFAULT_ZONE
    return name if _zone(name) is not None else DEFAULT_ZONE


def _zone(name: str):
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(name)
    except Exception:  # unknown name, or no tz data installed
        return None


def zone():
    """``ZoneInfo`` of the pubs, or None when no tz data is installed at all."""
    return _zone(zone_name())


def local_now() -> datetime:
    """Now at the pub, naive (comparable with stored night times)."""
    tz = zone()
    if tz is None:  # pragma: no cover - zoneinfo data missing
        return datetime.now()
    return datetime.now(tz).replace(tzinfo=None)


def local_today() -> date:
    return local_now().date()


def today_start() -> datetime:
    return datetime.combine(local_today(), time.min)


def to_utc(local: datetime) -> datetime:
    """Naive pub time -> naive UTC."""
    tz = zone()
    if tz is None:  # pragma: no cover
        return local
    return local.replace(tzinfo=tz).astimezone(timezone.utc).replace(tzinfo=None)


def from_utc(value: datetime) -> datetime:
    """Naive UTC (created_at and the like) -> naive pub time."""
    tz = zone()
    if tz is None:  # pragma: no cover
        return value
    return value.replace(tzinfo=timezone.utc).astimezone(tz).replace(tzinfo=None)


def local_iso(value: datetime) -> str:
    """ISO 8601 of a stored night time with the pub zone's offset."""
    tz = zone()
    if tz is None:  # pragma: no cover
        return value.isoformat()
    return value.replace(tzinfo=tz).isoformat()
