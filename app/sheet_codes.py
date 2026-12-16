#!/usr/bin/env python3
"""Team card check-in by answer-sheet code (quizarium answer sheets).

Every team gets printed answer sheets with a short code ("PZX") and a team
card to take home. The card's QR code opens ``/checkin/<league>/team`` for
that code and quiz night; players check in by name, an account is optional.
The code only identifies a team for that one night. When the quizmaster books
the night, each result row names the sheet code(s) the team played on (two
when the team got a replacement set: "HTZ MGX"); the players who checked in
with those codes are then booked for that team and show up in the player
table.

The link is signed per league, venue and night (not per code), so the answer
sheet generator only needs one link per night and appends the code. A made-up
code is harmless: nobody books it.
"""
from __future__ import annotations

import hmac
import re
from datetime import date, timedelta
from typing import Dict, Iterable, List, Optional
from urllib.parse import urlencode

from sqlalchemy.orm import Session

from .models import Event, EventPlayer, League, SheetCheckin, User
from .players import clean_name, deleted_name_key, name_key, record_user_attendance
from .quiz_results import ResultValidationError, normalize_venue
from .security_config import get_secret_key, sign_value

PURPOSE = "sheet-checkin"
SIG_LENGTH = 24
# The card says "gilt 7 Tage": players may check in from the quiz day on for a week.
VALID_DAYS = 7
CODE = re.compile(r"^[A-Z0-9]{2,6}$")
CODES_MAX = 4
SOURCE = "sheet"


def clean_code(value: Optional[str]) -> Optional[str]:
    code = (value or "").strip().upper()
    return code if CODE.match(code) else None


def parse_codes(value: Optional[str]) -> List[str]:
    """"HTZ MGX", "htz, mgx" or "HTZ+MGX" -> ["HTZ", "MGX"]; raises on a malformed code."""
    codes: List[str] = []
    for token in re.split(r"[\s,;+/&]+", (value or "").strip()):
        if not token:
            continue
        code = clean_code(token)
        if code is None:
            raise ResultValidationError(f"invalid_code:{token[:12]}")
        if code not in codes:
            codes.append(code)
    if len(codes) > CODES_MAX:
        raise ResultValidationError(f"too_many_codes:{' '.join(codes)}")
    return codes


def format_codes(codes: Iterable[str]) -> Optional[str]:
    joined = " ".join(codes)
    return joined or None


def signature(league_id: int, venue: str, day: date) -> str:
    value = f"{league_id}:{normalize_venue(venue)}:{day.isoformat()}"
    return sign_value(get_secret_key(), PURPOSE, value)[:SIG_LENGTH]


def signature_ok(league_id: int, venue: str, day: date, sig: Optional[str]) -> bool:
    return bool(sig) and hmac.compare_digest(signature(league_id, venue, day), str(sig))


def checkin_path(league: League, venue: str, day: date, code: Optional[str] = None) -> str:
    """Path of the team card QR code. Without ``code`` it ends in ``code=`` for the generator to fill."""
    query = urlencode({"venue": venue, "night": day.isoformat(), "sig": signature(league.id, venue, day)})
    return f"/checkin/{league.slug}/team?{query}&code={code or ''}"


def valid_until(day: date) -> date:
    return day + timedelta(days=VALID_DAYS)


def window_open(day: date, today: date) -> bool:
    return day <= today <= valid_until(day)


def lock_night(db: Session, event: Event) -> None:
    """Serialise check-ins and result saves of one night (row lock on the event)."""
    if event.id is not None:
        db.query(Event).filter(Event.id == event.id).with_for_update().populate_existing().one()


def typed_keys(name: str) -> set:
    """A typed name and its first word ("Matin K." -> matin k., matin)."""
    words = clean_name(name).split()
    return {name_key(clean_name(name)), name_key(words[0])} if words else set()


def own_name_keys(user: User) -> set:
    """Names a person with this account would type: username, display name, first name."""
    names = [user.username, user.display_name, getattr(user, "first_name", None)]
    names += [(n or "").split()[0] for n in names if (n or "").split()]
    return {name_key(clean_name(n)) for n in names if clean_name(n)}


def record_checkin(db: Session, event: Event, code: str, name: str, user: Optional[User] = None,
                   team_name: Optional[str] = None, claim_id: Optional[int] = None) -> SheetCheckin:
    """Idempotent per person and night: checking in again moves the person to the new code.

    ``claim_id``: the name-only check-in this browser made before logging in;
    the account takes it over instead of being listed a second time.
    """
    lock_night(db, event)
    name = clean_name(user.username if user is not None else name)
    key = name_key(name)
    checkin = None
    if user is not None:
        checkin = db.query(SheetCheckin).filter(SheetCheckin.event_id == event.id,
                                                SheetCheckin.user_id == user.id).first()
        if checkin is None and claim_id:
            checkin = db.query(SheetCheckin).filter(SheetCheckin.id == claim_id, SheetCheckin.event_id == event.id,
                                                    SheetCheckin.user_id.is_(None)).first()
            if checkin is not None and not typed_keys(checkin.name) & own_name_keys(user):
                checkin = None  # a shared phone: the name typed before is somebody else's
            if checkin is not None:
                if db.query(SheetCheckin.id).filter(SheetCheckin.event_id == event.id, SheetCheckin.name_key == key,
                                                    SheetCheckin.id != checkin.id).first():
                    checkin = None  # the username is taken by another row; keep both apart
                else:
                    # Its typed name goes: the player row is now the account's.
                    db.query(EventPlayer).filter(EventPlayer.event_id == event.id, EventPlayer.user_id.is_(None),
                                                 EventPlayer.name_key == checkin.name_key,
                                                 EventPlayer.source == SOURCE).delete(synchronize_session=False)
                    checkin.name, checkin.name_key = name, key
    if checkin is None:
        checkin = db.query(SheetCheckin).filter(SheetCheckin.event_id == event.id,
                                                SheetCheckin.name_key == key).first()
    if checkin is None:
        checkin = SheetCheckin(event_id=event.id, name=name, name_key=key)
        db.add(checkin)
    elif checkin.user_id is not None and (user is None or checkin.user_id != user.id):
        # The name belongs to an account that checked in: nobody else takes it over.
        raise ResultValidationError("name_taken")
    elif checkin.user_id is None and user is None and checkin.id != claim_id:
        # Another person (another browser) already checked in under this name tonight.
        raise ResultValidationError("name_checked_in")
    checkin.sheet_code = code
    checkin.user_id = user.id if user is not None else checkin.user_id
    checkin.team_name = clean_name(team_name) or checkin.team_name
    db.flush()
    attach_checkins(db, event)
    return checkin


def result_codes(event: Event) -> Dict[str, int]:
    """Sheet code -> team id of the night's booked results."""
    codes: Dict[str, int] = {}
    for result in event.results:
        for code in (result.sheet_codes or "").split():
            codes[code] = result.team_id
    return codes


def attach_checkins(db: Session, event: Event) -> int:
    """Book every sheet check-in of ``event`` whose code is on a result for that team.

    Players with an account are recorded like a QR check-in (they then see
    "Was hatte ich falsch?"); name-only players get a player row of their own.
    Check-ins whose code no team has (yet) stay waiting.
    """
    db.flush()
    db.expire(event, ["results"])
    teams = result_codes(event)
    booked = 0
    checkins = db.query(SheetCheckin).filter(SheetCheckin.event_id == event.id).all()
    wanted = {}
    for checkin in checkins:
        team_id = teams.get(checkin.sheet_code)
        if team_id is not None:
            wanted[checkin.id] = team_id
    # Sheet players whose code moved away from their team are released first.
    for player in db.query(EventPlayer).filter(EventPlayer.event_id == event.id, EventPlayer.source == SOURCE):
        if player.name_key.startswith("#deleted:"):
            continue  # tombstone of a deleted account (app.player_privacy): stays
        match = next((c for c in checkins if c.name_key == player.name_key or
                      (c.user_id is not None and c.user_id == player.user_id)), None)
        if match is None or wanted.get(match.id) != player.team_id:
            db.delete(player)
    db.flush()
    for checkin in checkins:
        team_id = wanted.get(checkin.id)
        if team_id is None:
            continue
        if checkin.user_id is not None and checkin.user is not None:
            record_user_attendance(db, event, checkin.user, team_id, source=SOURCE)
            booked += 1
            continue
        if db.query(EventPlayer.id).filter(EventPlayer.event_id == event.id,
                                           EventPlayer.name_key == deleted_name_key(checkin.name_key)).first():
            continue  # the person deleted their account; never re-publish the name
        player = db.query(EventPlayer).filter(EventPlayer.event_id == event.id,
                                              EventPlayer.name_key == checkin.name_key).first()
        if player is None:
            db.add(EventPlayer(event_id=event.id, team_id=team_id, name=checkin.name,
                               name_key=checkin.name_key, source=SOURCE))
        elif player.user_id is None and player.source == SOURCE:
            player.team_id = team_id
        else:
            continue  # a row the quizmaster typed (or an account's) wins: the check-in stays waiting
        booked += 1
    db.flush()
    db.expire(event, ["players"])
    return booked


def night_checkins(db: Session, event: Optional[Event]) -> List[dict]:
    """Check-ins of a night grouped by code, for the result form ("PZX: Anna, Ben")."""
    if event is None or event.id is None:
        return []
    booked = result_codes(event)
    groups: Dict[str, dict] = {}
    for checkin in (db.query(SheetCheckin).filter(SheetCheckin.event_id == event.id)
                    .order_by(SheetCheckin.sheet_code, SheetCheckin.name).all()):
        group = groups.setdefault(checkin.sheet_code, {"code": checkin.sheet_code, "names": [], "team_names": [],
                                                       "booked": checkin.sheet_code in booked})
        group["names"].append(checkin.name)
        if checkin.team_name and checkin.team_name not in group["team_names"]:
            group["team_names"].append(checkin.team_name)
    return list(groups.values())


def check_unique_codes(rows: Iterable) -> None:
    """A sheet code belongs to one team per night."""
    seen: Dict[str, str] = {}
    for row in rows:
        for code in getattr(row, "sheet_codes", None) or []:
            name = row.team_name
            if code in seen and seen[code].casefold() != (name or "").casefold():
                raise ResultValidationError(f"code_twice:{code}")
            seen[code] = name

