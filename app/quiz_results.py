#!/usr/bin/env python3
"""Quiz result booking shared by the webhook and the manual quizmaster form.

See docs/integrations/quiz-results-webhook.md for the public JSON contract.
"""
import hashlib
import hmac
import json
import os
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Dict, Iterable, List, Optional, Sequence

from sqlalchemy import func
from sqlalchemy.orm import Session

from .models import Event, EventResult, League, LeagueQuizmaster, QRCode, Team, User

SIGNATURE_HEADER = "X-LeagueLedger-Signature"
TIMESTAMP_HEADER = "X-LeagueLedger-Timestamp"
SECRET_ENV = "LEAGUELEDGER_RESULTS_WEBHOOK_SECRET"
DEFAULT_TOLERANCE_SECONDS = 300
MANUAL_SOURCE = "manual"


class ResultValidationError(ValueError):
    """Raised when submitted results cannot be booked."""


@dataclass
class ResultRow:
    team_name: str
    points: float
    rank: Optional[int] = None
    score: Optional[float] = None
    team_id: Optional[int] = None


# --------------------------------------------------------------------------- #
# Signatures
# --------------------------------------------------------------------------- #

def configured_secrets() -> List[str]:
    """Secrets accepted for inbound result webhooks.

    Several comma-separated secrets may be configured to rotate keys without
    downtime.
    """
    raw = os.getenv(SECRET_ENV, "")
    return [secret.strip() for secret in raw.split(",") if secret.strip()]


def compute_signature(secret: str, timestamp: str, body: bytes) -> str:
    message = timestamp.encode("utf-8") + b"." + body
    digest = hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def verify_signature(
    secrets: Sequence[str],
    timestamp: Optional[str],
    signature: Optional[str],
    body: bytes,
    now: Optional[float] = None,
    tolerance: int = DEFAULT_TOLERANCE_SECONDS,
) -> Optional[str]:
    """Return ``None`` if the signature is valid, otherwise an error code."""
    if not timestamp or not signature:
        return "missing_signature"
    try:
        sent_at = int(timestamp)
    except ValueError:
        return "invalid_timestamp"
    current = time.time() if now is None else now
    if abs(current - sent_at) > tolerance:
        return "stale_timestamp"
    for secret in secrets:
        if hmac.compare_digest(compute_signature(secret, timestamp, body), signature.strip()):
            return None
    return "invalid_signature"


def payload_fingerprint(payload: dict) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- #
# Booking
# --------------------------------------------------------------------------- #

def normalize_venue(value: Optional[str]) -> str:
    return " ".join((value or "").split()).casefold()


def assign_ranks(rows: List[ResultRow]) -> List[ResultRow]:
    """Fill missing ranks from points (competition ranking: 1, 1, 3)."""
    if all(row.rank is not None for row in rows):
        return rows
    ordered = sorted(rows, key=lambda row: row.points, reverse=True)
    previous_points = None
    previous_rank = 0
    for index, row in enumerate(ordered, start=1):
        if previous_points is None or row.points != previous_points:
            previous_rank = index
            previous_points = row.points
        if row.rank is None:
            row.rank = previous_rank
    return rows


def validate_rows(rows: Iterable[ResultRow]) -> List[ResultRow]:
    cleaned: List[ResultRow] = []
    seen = set()
    for row in rows:
        name = " ".join((row.team_name or "").split())
        if not name and not row.team_id:
            continue
        if row.points is None:
            raise ResultValidationError(f"missing_points:{name}")
        if row.points < 0:
            raise ResultValidationError(f"negative_points:{name}")
        if row.rank is not None and row.rank < 1:
            raise ResultValidationError(f"invalid_rank:{name}")
        key = row.team_id or name.casefold()
        if key in seen:
            raise ResultValidationError(f"duplicate_team:{name or row.team_id}")
        seen.add(key)
        row.team_name = name
        cleaned.append(row)
    if not cleaned:
        raise ResultValidationError("no_results")
    return assign_ranks(cleaned)


def resolve_team(db: Session, league: League, row: ResultRow) -> Team:
    """Find the league's team by id or (case-insensitive) name, or create it."""
    if row.team_id:
        team = db.query(Team).filter(Team.id == row.team_id, Team.league_id == league.id).first()
        if not team:
            raise ResultValidationError(f"unknown_team_id:{row.team_id}")
        return team
    team = (
        db.query(Team)
        .filter(Team.league_id == league.id, func.lower(Team.name) == row.team_name.lower())
        .first()
    )
    if team:
        return team
    team = Team(name=row.team_name, league_id=league.id, is_active=True, is_public=True)
    db.add(team)
    db.flush()
    return team


def replace_results(
    db: Session,
    event: Event,
    league: League,
    rows: Sequence[ResultRow],
    entered_by: Optional[int] = None,
) -> List[EventResult]:
    """Replace all results of ``event`` with ``rows`` (caller commits)."""
    rows = validate_rows(rows)
    teams = [resolve_team(db, league, row) for row in rows]
    if len({team.id for team in teams}) != len(teams):
        raise ResultValidationError("duplicate_team")
    for existing in list(event.results):
        db.delete(existing)
    db.flush()
    booked = []
    for row, team in zip(rows, teams):
        result = EventResult(
            event_id=event.id,
            team_id=team.id,
            rank=row.rank,
            points=float(row.points),
            score=row.score,
            source=event.source or MANUAL_SOURCE,
            entered_by=entered_by,
        )
        db.add(result)
        booked.append(result)
    db.flush()
    db.expire(event, ["results"])
    return booked


# --------------------------------------------------------------------------- #
# Quizmaster scope
# --------------------------------------------------------------------------- #

@dataclass
class QuizmasterScope:
    league: League
    venues: List[str]
    all_venues: bool = False


def quizmaster_scopes(db: Session, user: User) -> List[QuizmasterScope]:
    """Leagues (and venues) a user may enter results for."""
    if user is None:
        return []
    if user.is_admin:
        leagues = db.query(League).filter(League.is_active == True).order_by(League.name).all()
        return [QuizmasterScope(league=league, venues=[], all_venues=True) for league in leagues]
    grants = (
        db.query(LeagueQuizmaster)
        .join(League, League.id == LeagueQuizmaster.league_id)
        .filter(LeagueQuizmaster.user_id == user.id, League.is_active == True)
        .order_by(League.name)
        .all()
    )
    scopes: Dict[int, QuizmasterScope] = {}
    for grant in grants:
        scope = scopes.setdefault(grant.league_id, QuizmasterScope(league=grant.league, venues=[]))
        if grant.venue is None or not grant.venue.strip():
            scope.all_venues = True
        elif grant.venue.strip() not in scope.venues:
            scope.venues.append(grant.venue.strip())
    return list(scopes.values())


def is_quizmaster(db: Session, user: Optional[User]) -> bool:
    if user is None:
        return False
    if user.is_admin:
        return True
    return db.query(LeagueQuizmaster.id).filter(LeagueQuizmaster.user_id == user.id).first() is not None


def can_enter_results(db: Session, user: Optional[User], league_id: int, venue: str) -> bool:
    for scope in quizmaster_scopes(db, user):
        if scope.league.id != league_id:
            continue
        if scope.all_venues:
            return True
        return normalize_venue(venue) in {normalize_venue(v) for v in scope.venues}
    return False


def can_edit_event(db: Session, user: Optional[User], event: Event) -> bool:
    if user is None or event.source not in (None, MANUAL_SOURCE):
        return False
    if user.is_admin:
        return True
    return event.quizmaster_id == user.id and can_enter_results(
        db, user, event.league_id, event.location or ""
    )


# --------------------------------------------------------------------------- #
# Standings
# --------------------------------------------------------------------------- #

def league_venues(db: Session, league_id: int) -> List[str]:
    rows = (
        db.query(Event.location)
        .filter(Event.league_id == league_id, Event.location.isnot(None), Event.location != "")
        .join(EventResult, EventResult.event_id == Event.id)
        .distinct()
        .all()
    )
    return sorted({row[0] for row in rows}, key=str.casefold)


def league_standings(
    db: Session,
    league_id: int,
    cutoff: Optional[datetime] = None,
    venue: Optional[str] = None,
) -> List[dict]:
    """Combined team standings: QR-code points plus booked quiz results.

    Results from every quizmaster (manual entry and webhooks) count towards the
    same league. With ``venue`` only quiz nights (and event-bound QR codes) at
    that venue are counted.
    """
    venue_key = normalize_venue(venue) if venue else None

    result_query = (
        db.query(
            EventResult.team_id,
            func.coalesce(func.sum(EventResult.points), 0),
            func.count(EventResult.id),
            func.count(func.distinct(Event.quizmaster_name)),
        )
        .join(Event, Event.id == EventResult.event_id)
        .filter(Event.league_id == league_id)
    )
    if cutoff:
        result_query = result_query.filter(Event.event_date >= cutoff)
    if venue_key:
        result_query = result_query.filter(func.lower(func.trim(Event.location)) == venue.strip().lower())
    result_points = {
        team_id: (float(points or 0), int(nights or 0), int(qms or 0))
        for team_id, points, nights, qms in result_query.group_by(EventResult.team_id).all()
    }

    qr_query = (
        db.query(QRCode.redeemed_at_team, func.coalesce(func.sum(QRCode.points), 0))
        .join(Team, Team.id == QRCode.redeemed_at_team)
        .filter(Team.league_id == league_id)
    )
    if cutoff:
        qr_query = qr_query.filter(QRCode.redeemed_at >= cutoff)
    if venue_key:
        qr_query = qr_query.join(Event, Event.id == QRCode.event_id).filter(
            func.lower(func.trim(Event.location)) == venue.strip().lower()
        )
    qr_points = {
        team_id: float(points or 0)
        for team_id, points in qr_query.group_by(QRCode.redeemed_at_team).all()
    }

    teams = db.query(Team).filter(Team.league_id == league_id).all()
    standings = []
    for team in teams:
        res_points, nights, _ = result_points.get(team.id, (0.0, 0, 0))
        qr = qr_points.get(team.id, 0.0)
        if venue_key and team.id not in result_points and team.id not in qr_points:
            continue
        if team.is_active is False and team.id not in result_points and team.id not in qr_points:
            continue
        total = res_points + qr
        standings.append({
            "id": team.id,
            "name": team.name,
            "points": int(total) if float(total).is_integer() else round(total, 2),
            "result_points": res_points,
            "qr_points": qr,
            "quiz_nights": nights,
            "change": 0,
        })

    standings.sort(key=lambda entry: (-float(entry["points"]), entry["name"].casefold()))
    previous_points = None
    previous_rank = 0
    for index, entry in enumerate(standings, start=1):
        if entry["points"] != previous_points:
            previous_rank = index
            previous_points = entry["points"]
        entry["rank"] = previous_rank
    return standings


def recent_result_events(db: Session, league_id: int, venue: Optional[str] = None, limit: int = 5):
    query = (
        db.query(Event)
        .filter(Event.league_id == league_id)
        .filter(Event.results.any())
        .order_by(Event.event_date.desc(), Event.id.desc())
    )
    if venue:
        query = query.filter(func.lower(func.trim(Event.location)) == venue.strip().lower())
    return query.limit(limit).all()


def timeframe_cutoff(timeframe: str) -> Optional[datetime]:
    if timeframe == "week":
        return datetime.now() - timedelta(days=7)
    if timeframe == "month":
        return datetime.now() - timedelta(days=30)
    return None
