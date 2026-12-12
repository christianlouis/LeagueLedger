"""iCalendar (RFC 5545) feed of a league's quiz nights (issue #213).

Times in LeagueLedger are the venue's wall-clock time (naive datetimes); the
feed publishes them as Europe/Berlin local time with a VTIMEZONE block, so
calendar apps show 19:00 whatever the server's time zone is. With another
``TZ_LOCAL`` the times go out in UTC instead (app/localtime.py).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Iterable, List, Optional
from urllib.parse import urlsplit

from . import localtime
from .base_url import public_base_url  # noqa: F401  (imported from here by the views)

TZID = "Europe/Berlin"
PRODID = "-//LeagueLedger//Quiz nights//DE"
DEFAULT_DURATION = timedelta(hours=3)
FOLD_OCTETS = 75

# Europe/Berlin since 1996: CET/CEST, switching on the last Sunday of March
# and October (the EU rule). Enough for every calendar app to resolve TZID.
VTIMEZONE = [
    "BEGIN:VTIMEZONE",
    f"TZID:{TZID}",
    "BEGIN:DAYLIGHT",
    "TZOFFSETFROM:+0100",
    "TZOFFSETTO:+0200",
    "TZNAME:CEST",
    "DTSTART:19700329T020000",
    "RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=-1SU",
    "END:DAYLIGHT",
    "BEGIN:STANDARD",
    "TZOFFSETFROM:+0200",
    "TZOFFSETTO:+0100",
    "TZNAME:CET",
    "DTSTART:19701025T030000",
    "RRULE:FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU",
    "END:STANDARD",
    "END:VTIMEZONE",
]


def uid_host(base_url: str) -> str:
    return (urlsplit(base_url).hostname or "leagueledger").lower()


def sequence_of(created: Optional[datetime], updated: Optional[datetime]) -> int:
    """A SEQUENCE that grows with every change: seconds between creation and last update."""
    if created is None or updated is None:
        return 0
    return max(0, int((updated - created).total_seconds()))


def local_iso(value: datetime) -> str:
    """ISO 8601 with the offset of the pubs' zone (``TZ_LOCAL``, default Europe/Berlin)."""
    return localtime.local_iso(value)


def escape_text(value: Optional[str]) -> str:
    """Escape a TEXT value (RFC 5545 3.3.11)."""
    text = (value or "").replace("\r\n", "\n").replace("\r", "\n")
    return (text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
            .replace("\n", "\\n"))


def fold(line: str) -> str:
    """Fold a content line at 75 octets without splitting a UTF-8 character (RFC 5545 3.1)."""
    encoded = line.encode("utf-8")
    if len(encoded) <= FOLD_OCTETS:
        return line
    parts: List[str] = []
    current = ""
    size = 0
    limit = FOLD_OCTETS
    for char in line:
        width = len(char.encode("utf-8"))
        if size + width > limit:
            parts.append(current)
            current, size = "", 0
            limit = FOLD_OCTETS - 1  # continuation lines start with a space
        current += char
        size += width
    parts.append(current)
    return "\r\n ".join(parts)


def _local(value: datetime) -> str:
    return value.strftime("%Y%m%dT%H%M%S")


def _utc_stamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _date(value: date) -> str:
    return value.strftime("%Y%m%d")


def build_calendar(name: str, events: Iterable[dict], now: Optional[datetime] = None) -> str:
    """Render the VCALENDAR.

    Each event dict has ``uid``, ``start`` (naive local datetime), ``all_day``,
    ``summary``, ``location``, ``description``, ``url`` and ``cancelled``, and
    optionally ``last_modified`` (naive UTC datetime) and ``sequence``.
    """
    stamp = _utc_stamp(now or datetime.now(timezone.utc))
    zone_name = localtime.zone_name()
    berlin = zone_name == TZID
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        f"PRODID:{PRODID}",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{escape_text(name)}",
        f"X-WR-TIMEZONE:{zone_name}",
        "REFRESH-INTERVAL;VALUE=DURATION:PT6H",
        "X-PUBLISHED-TTL:PT6H",
        *(VTIMEZONE if berlin else []),
    ]
    for event in events:
        start: datetime = event["start"]
        lines += ["BEGIN:VEVENT", f"UID:{event['uid']}", f"DTSTAMP:{stamp}"]
        if event.get("last_modified"):
            lines.append(f"LAST-MODIFIED:{_utc_stamp(event['last_modified'].replace(tzinfo=timezone.utc))}")
        lines.append(f"SEQUENCE:{int(event.get('sequence') or 0)}")
        if event.get("all_day"):
            lines += [f"DTSTART;VALUE=DATE:{_date(start.date())}",
                      f"DTEND;VALUE=DATE:{_date(start.date() + timedelta(days=1))}"]
        else:
            if berlin:
                lines += [f"DTSTART;TZID={TZID}:{_local(start)}",
                          f"DTEND;TZID={TZID}:{_local(start + DEFAULT_DURATION)}"]
            else:
                # Another TZ_LOCAL: no VTIMEZONE block for it here, so the times go
                # out as UTC, which every calendar app converts by itself.
                end = start + DEFAULT_DURATION
                lines += [f"DTSTART:{_utc_stamp(localtime.to_utc(start).replace(tzinfo=timezone.utc))}",
                          f"DTEND:{_utc_stamp(localtime.to_utc(end).replace(tzinfo=timezone.utc))}"]
        lines.append(f"SUMMARY:{escape_text(event['summary'])}")
        if event.get("location"):
            lines.append(f"LOCATION:{escape_text(event['location'])}")
        if event.get("description"):
            lines.append(f"DESCRIPTION:{escape_text(event['description'])}")
        if event.get("url"):
            lines.append(f"URL:{event['url']}")
        lines.append("STATUS:CANCELLED" if event.get("cancelled") else "STATUS:CONFIRMED")
        lines.append("TRANSP:OPAQUE")
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return "".join(fold(line) + "\r\n" for line in lines)
