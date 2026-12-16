#!/usr/bin/env python3
"""Quiz result booking shared by the webhook and the manual quizmaster form.

See docs/integrations/quiz-results-webhook.md for the public JSON contract.
"""
import hashlib
import hmac
import json
import logging
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Dict, Iterable, List, Optional, Sequence

from sqlalchemy import and_, func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .models import (
    Event,
    EventChange,
    EventResult,
    League,
    LeagueQuizmaster,
    QRCode,
    QRRedemption,
    Team,
    User,
    VenuePublican,
)
from .pubs import LeagueFrozenError, league_frozen

SIGNATURE_HEADER = "X-LeagueLedger-Signature"
TIMESTAMP_HEADER = "X-LeagueLedger-Timestamp"
SECRET_ENV = "LEAGUELEDGER_RESULTS_WEBHOOK_SECRET"
DEFAULT_TOLERANCE_SECONDS = 300
MANUAL_SOURCE = "manual"

logger = logging.getLogger(__name__)


class ResultValidationError(ValueError):
    """Raised when submitted results cannot be booked."""


@dataclass
class ResultRow:
    team_name: str
    points: float
    rank: Optional[int] = None
    score: Optional[float] = None
    team_id: Optional[int] = None
    # Player names for the individual table; None = leave players untouched.
    players: Optional[List[str]] = None
    # Points per round from the score sheet; ``points`` is then their sum.
    round_scores: Optional[List[float]] = None
    # Estimate-question deviation; the smaller one wins a tie on points.
    tiebreak: Optional[float] = None
    # Answer-sheet codes the team played on ("HTZ", or "HTZ", "MGX" after a
    # replacement set); None = keep what the result had (webhook deliveries).
    sheet_codes: Optional[List[str]] = None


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


def competition_ranks(scores: Sequence[float]) -> List[int]:
    """Standard competition ranking ("1224") for ``scores``, in input order.

    Equal scores share a placement and the following placement is skipped.
    """
    order = sorted(range(len(scores)), key=lambda i: scores[i], reverse=True)
    ranks = [0] * len(scores)
    previous_score = None
    previous_rank = 0
    for position, index in enumerate(order, start=1):
        if previous_score is None or scores[index] != previous_score:
            previous_rank = position
            previous_score = scores[index]
        ranks[index] = previous_rank
    return ranks


def night_ranks(entries: Sequence[tuple]) -> List[int]:
    """Placements of one quiz night from ``(quiz_points, tiebreak)`` pairs.

    More quiz points rank higher. On equal points the smaller estimate
    deviation (``tiebreak``) wins; a team with a deviation beats one without.
    Teams that are still equal share the placement (1, 2, 2, 4).
    """
    keys = [
        (float(points or 0), float("inf") if tiebreak is None else float(tiebreak))
        for points, tiebreak in entries
    ]
    order = sorted(range(len(keys)), key=lambda i: (-keys[i][0], keys[i][1]))
    ranks = [0] * len(keys)
    previous_key = None
    previous_rank = 0
    for position, index in enumerate(order, start=1):
        if keys[index] != previous_key:
            previous_rank = position
            previous_key = keys[index]
        ranks[index] = previous_rank
    return ranks


def assign_ranks(rows: List[ResultRow]) -> List[ResultRow]:
    """Set each row's placement from its quiz points and tie-break (1, 2, 2, 4).

    Placements are always derived from the points so that league points stay
    reproducible; a rank sent by the client is ignored.
    """
    ranks = night_ranks([(row.points, row.tiebreak) for row in rows])
    for row, rank in zip(rows, ranks, strict=True):
        row.rank = rank
    return rows


# --------------------------------------------------------------------------- #
# League scoring
# --------------------------------------------------------------------------- #

DEFAULT_PLACEMENT_POINTS: List[int] = [10, 8, 6, 5, 4, 3, 2, 1]
MAX_PLACEMENT_ENTRIES = 50


def parse_placement_points(value) -> List[float]:
    """Validate a placement table and return it as a list of numbers.

    Accepts a list, a JSON array string or a comma-separated string (the
    generic admin form stores JSON columns as text). Entries must be
    non-negative and must not increase. Raises ``ValueError`` otherwise.
    """
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("["):
            value = json.loads(text)
        else:
            value = [part for part in text.replace(";", ",").split(",") if part.strip()]
    if not isinstance(value, (list, tuple)) or not value:
        raise ValueError("placement table must be a non-empty list")
    if len(value) > MAX_PLACEMENT_ENTRIES:
        raise ValueError(f"placement table has more than {MAX_PLACEMENT_ENTRIES} entries")
    table: List[float] = []
    for entry in value:
        if isinstance(entry, bool):
            raise ValueError("placement points must be numbers")
        number = float(entry)
        if number != number or number < 0:
            raise ValueError("placement points must be non-negative numbers")
        if table and number > table[-1]:
            raise ValueError("placement points must not increase with the placement")
        table.append(int(number) if number.is_integer() else number)
    return table


def placement_table(league: Optional[League]) -> List[float]:
    """The league's placement table, or the default one."""
    raw = getattr(league, "placement_points", None)
    if raw in (None, "", []):
        return list(DEFAULT_PLACEMENT_POINTS)
    try:
        return parse_placement_points(raw)
    except (TypeError, ValueError):
        logger.warning("League %s has an invalid placement table; using the default",
                       getattr(league, "id", None))
        return list(DEFAULT_PLACEMENT_POINTS)


def points_for_placement(table: Sequence[float], placement: int) -> float:
    """League points for ``placement``; the last entry covers all lower ones."""
    if placement < 1:
        raise ValueError("placement must be 1 or higher")
    return table[min(placement, len(table)) - 1]


def validate_rows(rows: Iterable[ResultRow]) -> List[ResultRow]:
    cleaned: List[ResultRow] = []
    seen = set()
    for row in rows:
        name = " ".join((row.team_name or "").split())
        if not name and not row.team_id:
            continue
        if row.round_scores is not None:
            if any(value is not None and value < 0 for value in row.round_scores):
                raise ResultValidationError(f"negative_points:{name}")
            if all(value is None for value in row.round_scores):
                row.round_scores = None
        if row.round_scores is not None:
            total = sum(value or 0 for value in row.round_scores)
            # Strip float artifacts (0.1 + 0.2) without losing submitted precision.
            total = round(total, 9)
            total = int(total) if float(total).is_integer() else total
            if row.points is not None and abs(float(row.points) - total) > 1e-6:
                raise ResultValidationError(f"sum_mismatch:{name}")
            row.points = total
        if row.points is None:
            raise ResultValidationError(f"missing_points:{name}")
        if row.points < 0:
            raise ResultValidationError(f"negative_points:{name}")
        if row.tiebreak is not None and row.tiebreak < 0:
            raise ResultValidationError(f"negative_tiebreak:{name}")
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
    from .team_merge import find_by_alias

    # Same name written differently ("Quizzly Bärs") or a remembered alias
    # from an earlier merge: book the existing team instead of a new one.
    team = find_by_alias(db, league.id, row.team_name)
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
    from .sheet_codes import attach_checkins, check_unique_codes, format_codes, lock_night

    rows = validate_rows(rows)
    check_unique_codes(rows)
    lock_night(db, event)  # a team card scan at the same moment waits for this save
    teams = [resolve_team(db, league, row) for row in rows]
    if len({team.id for team in teams}) != len(teams):
        raise ResultValidationError("duplicate_team")
    kept_codes = {result.team_id: result.sheet_codes for result in event.results}
    for existing in list(event.results):
        db.delete(existing)
    db.flush()
    booked = []
    for row, team in zip(rows, teams, strict=True):
        result = EventResult(
            event_id=event.id,
            team_id=team.id,
            rank=row.rank,
            points=float(row.points),
            score=row.score,
            round_scores=list(row.round_scores) if row.round_scores is not None else None,
            tiebreak=row.tiebreak,
            source=event.source or MANUAL_SOURCE,
            entered_by=entered_by,
            sheet_codes=(format_codes(row.sheet_codes) if row.sheet_codes is not None
                         else kept_codes.get(team.id)),
        )
        db.add(result)
        booked.append(result)
    db.flush()
    from .players import book_manual_players, parse_player_names

    # Only teams that sent a roster get it replaced; ``players`` omitted for a
    # team keeps that team's typed players, an explicit [] clears them.
    book_manual_players(
        db,
        event,
        [(team.id, parse_player_names(row.players))
         for row, team in zip(rows, teams, strict=True) if row.players is not None],
        source=event.source or MANUAL_SOURCE,
        result_team_ids=[team.id for team in teams],
    )
    # Players who scanned a team card of one of these sheet codes join that team.
    attach_checkins(db, event)
    db.expire(event, ["results", "players"])
    return booked


# --------------------------------------------------------------------------- #
# Quizmaster scope
# --------------------------------------------------------------------------- #

@dataclass
class QuizmasterScope:
    league: League
    venues: List[str]
    all_venues: bool = False
    # Venues where the user is the publican (owner); a subset of ``venues``.
    publican_venues: List[str] = field(default_factory=list)


def _venue_in(venue: Optional[str], venues: Iterable[str]) -> bool:
    return normalize_venue(venue) in {normalize_venue(v) for v in venues}


def publican_grants(db: Session, user: Optional[User]) -> list:
    """Publican rights of ``user``: per-venue grants plus those from their pubs.

    Pub publicans (multi-pub, ``app.pubs``) get the same rights for their pub's
    nights in every league the pub runs; those grants are ``PubGrant`` objects
    with the same attributes as ``VenuePublican`` rows.
    """
    if user is None:
        return []
    from .pubs import pub_publican_grants

    grants: list = (
        db.query(VenuePublican)
        .join(League, League.id == VenuePublican.league_id)
        .filter(VenuePublican.user_id == user.id, League.is_active == True)  # noqa: E712
        .all()
    )
    seen = {(grant.league_id, normalize_venue(grant.venue)) for grant in grants}
    for grant in pub_publican_grants(db, user):
        key = (grant.league_id, normalize_venue(grant.venue))
        if key not in seen:
            seen.add(key)
            grants.append(grant)
    return grants


def is_publican(db: Session, user: Optional[User], league_id: int, venue: Optional[str]) -> bool:
    if user is None or not venue:
        return False
    return any(
        grant.league_id == league_id and normalize_venue(grant.venue) == normalize_venue(venue)
        for grant in publican_grants(db, user)
    )


def quizmaster_scopes(db: Session, user: User) -> List[QuizmasterScope]:
    """Leagues (and venues) a user may enter results for.

    Quizmasters get the venues of their grants, publicans the venues they own.
    """
    if user is None:
        return []
    if user.is_admin:
        leagues = db.query(League).filter(League.is_active == True, League.pub_group_id.is_(None)).order_by(League.name).all()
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
    for grant in publican_grants(db, user):
        scope = scopes.setdefault(grant.league_id, QuizmasterScope(league=grant.league, venues=[]))
        venue = grant.venue.strip()
        if venue not in scope.venues:
            scope.venues.append(venue)
        if venue not in scope.publican_venues:
            scope.publican_venues.append(venue)
    return sorted(scopes.values(), key=lambda scope: scope.league.name.casefold())


def is_quizmaster(db: Session, user: Optional[User]) -> bool:
    if user is None:
        return False
    if user.is_admin:
        return True
    if db.query(LeagueQuizmaster.id).filter(LeagueQuizmaster.user_id == user.id).first() is not None:
        return True
    if db.query(VenuePublican.id).filter(VenuePublican.user_id == user.id).first() is not None:
        return True
    from .pubs import is_pub_publican

    return is_pub_publican(db, user)


def can_enter_results(db: Session, user: Optional[User], league_id: int, venue: str) -> bool:
    for scope in quizmaster_scopes(db, user):
        if scope.league.id != league_id:
            continue
        if scope.all_venues:
            return True
        return _venue_in(venue, scope.venues)
    return False


def _quizmaster_grants(db: Session, user: User, league_id: int, venue: Optional[str]) -> List[LeagueQuizmaster]:
    """The user's quizmaster grants that cover ``venue`` in the league."""
    grants = (
        db.query(LeagueQuizmaster)
        .join(League, League.id == LeagueQuizmaster.league_id)
        .filter(LeagueQuizmaster.user_id == user.id, LeagueQuizmaster.league_id == league_id,
                League.is_active == True)  # noqa: E712
        .all()
    )
    return [
        grant for grant in grants
        if not (grant.venue or "").strip() or normalize_venue(grant.venue) == normalize_venue(venue)
    ]


def can_edit_event(db: Session, user: Optional[User], event: Event) -> bool:
    """Who may change a night's results.

    The quizmaster who owns the night, the publican of its venue, a quizmaster
    the publican allowed to correct every night of the venue, and admins.
    Nights delivered by a webhook are corrected by a new delivery instead.
    """
    if user is None or event.source not in (None, MANUAL_SOURCE):
        return False
    if user.is_admin:
        return True
    if is_publican(db, user, event.league_id, event.location):
        return True
    grants = _quizmaster_grants(db, user, event.league_id, event.location or "")
    if not grants:
        return False
    return event.quizmaster_id == user.id or any(grant.can_edit_all_nights for grant in grants)


def can_merge_teams(db: Session, user: Optional[User], league_id: int) -> bool:
    """Admins, publicans of a venue in the league and quizmasters with that right."""
    if user is None:
        return False
    if user.is_admin:
        return True
    if any(grant.league_id == league_id for grant in publican_grants(db, user)):
        return True
    return db.query(LeagueQuizmaster.id).join(League, League.id == LeagueQuizmaster.league_id).filter(
        LeagueQuizmaster.user_id == user.id, LeagueQuizmaster.league_id == league_id,
        LeagueQuizmaster.can_merge_teams == True,  # noqa: E712
        League.is_active == True,  # noqa: E712
    ).first() is not None


def visible_events_query(db: Session, user: User):
    """Quiz nights shown on the quizmaster page: own nights plus every night of owned venues."""
    query = db.query(Event).filter(Event.results.any() | (Event.status == STATUS_DRAFT))
    if user.is_admin:
        return query
    conditions = [Event.quizmaster_id == user.id]
    for grant in publican_grants(db, user):
        conditions.append((Event.league_id == grant.league_id)
                          & (func.lower(func.trim(Event.location)) == grant.venue.strip().lower()))
    for grant in db.query(LeagueQuizmaster).filter(LeagueQuizmaster.user_id == user.id,
                                                   LeagueQuizmaster.can_edit_all_nights == True).all():  # noqa: E712
        condition = Event.league_id == grant.league_id
        if (grant.venue or "").strip():
            condition = condition & (func.lower(func.trim(Event.location)) == grant.venue.strip().lower())
        conditions.append(condition)
    return query.filter(or_(*conditions))


def record_change(db: Session, event: Event, user: Optional[User], action: str, summary: str = "") -> None:
    db.add(EventChange(event_id=event.id, user_id=user.id if user else None, action=action,
                       summary=(summary or "")[:255] or None))


# --------------------------------------------------------------------------- #
# Standings
# --------------------------------------------------------------------------- #

STATUS_DRAFT = "draft"
STATUS_PUBLISHED = "published"
# Season plan (issue #213): a night announced in advance has no results yet.
# Neither status counts anywhere; entering results turns a planned night into
# a draft or published one. Cancelled nights stay visible to managers only.
STATUS_PLANNED = "planned"
STATUS_CANCELLED = "cancelled"


def published_only():
    """Filter for nights that count: drafts stay hidden until published."""
    return (Event.status == STATUS_PUBLISHED) | (Event.status == None)  # noqa: E711


def league_venues(db: Session, league_id: int) -> List[str]:
    rows = (
        db.query(Event.location)
        .filter(Event.league_id == league_id, Event.location.isnot(None), Event.location != "")
        .filter(published_only())
        .join(EventResult, EventResult.event_id == Event.id)
        .distinct()
        .all()
    )
    return sorted({row[0] for row in rows}, key=str.casefold)


def event_placements(event: Event) -> List[tuple]:
    """``(result, placement, league_points)`` for every result of ``event``."""
    results = list(event.results)
    table = placement_table(event.league)
    placements = night_ranks([(result.points, result.tiebreak) for result in results])
    return [
        (result, placement, points_for_placement(table, placement))
        for result, placement in zip(results, placements, strict=True)
    ]


def _number(value: float):
    value = float(value or 0)
    return int(value) if value.is_integer() else round(value, 2)


def standings_sort_key(entry: dict, qr_tiebreaker: bool = False) -> tuple:
    """Ranking order: league points, quiz points, (QR points), wins, name."""
    key = [-float(entry["league_points"]), -float(entry["quiz_points"])]
    if qr_tiebreaker:
        key.append(-float(entry["qr_points"]))
    key.append(-int(entry["wins"]))
    return tuple(key)


def league_standings(
    db: Session,
    league_id: int,
    cutoff: Optional[datetime] = None,
    venue: Optional[str] = None,
    until: Optional[datetime] = None,
    around_event: Optional[Event] = None,
    include_event: bool = True,
) -> List[dict]:
    """League table built from the placements of every quiz night.

    Per quiz night each team gets league points for its placement (from the
    league's placement table; equal quiz points share the placement, 1-2-2-4).
    Teams are ordered by league points, then total quiz points (like goal
    difference), then - only if the league enables it - QR-code points, then
    wins, then name. QR-code points are always reported in ``qr_points``.

    Results from every quizmaster (manual entry and webhooks) count towards the
    same league. With ``venue`` only quiz nights (and event-bound QR codes) at
    that venue are counted.

    With ``around_event`` only nights up to that event count, ordered by
    (event_date, id) so two nights on the same day stay apart; the event itself
    counts only with ``include_event``. QR points then count up to its start.
    """
    league = db.get(League, league_id)
    table = placement_table(league)
    qr_tiebreaker = bool(getattr(league, "qr_points_tiebreaker", False))
    venue_key = normalize_venue(venue) if venue else None

    result_query = (
        db.query(EventResult.event_id, EventResult.team_id, EventResult.points, EventResult.tiebreak)
        .join(Event, Event.id == EventResult.event_id)
        .filter(Event.league_id == league_id)
        .filter(published_only())
    )
    if cutoff:
        result_query = result_query.filter(Event.event_date >= cutoff)
    if until:
        result_query = result_query.filter(Event.event_date < until)
    if around_event is not None:
        same_time = Event.event_date == around_event.event_date
        id_bound = Event.id <= around_event.id if include_event else Event.id < around_event.id
        result_query = result_query.filter(
            or_(Event.event_date < around_event.event_date, and_(same_time, id_bound))
        )
    if venue_key:
        result_query = result_query.filter(func.lower(func.trim(Event.location)) == venue.strip().lower())

    nights: Dict[int, List[tuple]] = {}
    for event_id, team_id, points, tiebreak in result_query.all():
        nights.setdefault(event_id, []).append((team_id, float(points or 0), tiebreak))

    totals: Dict[int, dict] = {}
    for rows in nights.values():
        placements = night_ranks([(points, tiebreak) for _, points, tiebreak in rows])
        for (team_id, points, _), placement in zip(rows, placements, strict=True):
            stats = totals.setdefault(team_id, {"league": 0.0, "quiz": 0.0, "wins": 0, "nights": 0})
            stats["league"] += points_for_placement(table, placement)
            stats["quiz"] += points
            stats["wins"] += 1 if placement == 1 else 0
            stats["nights"] += 1

    # QR points come from the redemption audit table, so every use of a
    # multi-use code counts; redemptions of deleted codes no longer count.
    qr_query = (
        db.query(QRRedemption.team_id, func.coalesce(func.sum(QRRedemption.points), 0))
        .join(Team, Team.id == QRRedemption.team_id)
        .filter(Team.league_id == league_id, QRRedemption.qr_code_id.isnot(None))
    )
    if cutoff:
        qr_query = qr_query.filter(QRRedemption.redeemed_at >= cutoff)
    if until:
        qr_query = qr_query.filter(QRRedemption.redeemed_at < until)
    if around_event is not None:
        qr_cutoff = around_event.event_date
        if include_event:
            # Redemptions of this night count; those of the next night do not.
            next_night = (
                db.query(Event.event_date)
                .filter(Event.league_id == league_id, published_only(), Event.id != around_event.id,
                        or_(Event.event_date > around_event.event_date,
                            and_(Event.event_date == around_event.event_date, Event.id > around_event.id)))
                .order_by(Event.event_date, Event.id)
                .first()
            )
            qr_cutoff = next_night[0] if next_night else None
            if qr_cutoff is not None and qr_cutoff == around_event.event_date:
                qr_cutoff = around_event.event_date + timedelta(microseconds=1)
        if qr_cutoff is not None:
            qr_query = qr_query.filter(QRRedemption.redeemed_at < qr_cutoff)
    if venue_key:
        qr_query = (
            qr_query.join(QRCode, QRCode.id == QRRedemption.qr_code_id)
            .join(Event, Event.id == QRCode.event_id)
            .filter(func.lower(func.trim(Event.location)) == venue.strip().lower())
        )
    qr_points = {
        team_id: float(points or 0)
        for team_id, points in qr_query.group_by(QRRedemption.team_id).all()
    }

    teams = db.query(Team).filter(Team.league_id == league_id).all()
    standings = []
    for team in teams:
        stats = totals.get(team.id)
        qr = qr_points.get(team.id, 0.0)
        has_activity = stats is not None or team.id in qr_points
        if (venue_key or cutoff or until or around_event is not None) and not has_activity:
            continue
        if team.is_active is False and not has_activity:
            continue
        stats = stats or {"league": 0.0, "quiz": 0.0, "wins": 0, "nights": 0}
        standings.append({
            "id": team.id,
            "name": team.name,
            "league_points": _number(stats["league"]),
            "quiz_points": _number(stats["quiz"]),
            "wins": stats["wins"],
            "quiz_nights": stats["nights"],
            "qr_points": _number(qr),
            "change": 0,
        })

    standings.sort(key=lambda entry: standings_sort_key(entry, qr_tiebreaker) + (entry["name"].casefold(),))
    previous_key = None
    previous_rank = 0
    for index, entry in enumerate(standings, start=1):
        key = standings_sort_key(entry, qr_tiebreaker)
        if key != previous_key:
            previous_rank = index
            previous_key = key
        entry["rank"] = previous_rank
    return standings


def recent_result_events(db: Session, league_id: int, venue: Optional[str] = None, limit: int = 5):
    query = (
        db.query(Event)
        .filter(Event.league_id == league_id)
        .filter(Event.results.any())
        .filter(published_only())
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


NIGHT_KEY_PREFIX = "night:"
# A trial night ("Probeabend") from the setup wizard (#220): a draft whose
# ``external_id`` starts with this prefix. It always stays a draft (so it never
# counts), check-ins and the results form never pick it up as tonight's night,
# and the publican deletes it once they have tried things out.
TRIAL_NIGHT_PREFIX = "trial:"


# EventChange action that remembers the teams a trial night created (so deleting
# the trial removes exactly those teams); never shown in the change log.
TRIAL_TEAMS_ACTION = "trial_teams"


def is_trial_night(event: Optional[Event]) -> bool:
    return bool(event is not None and event.source == MANUAL_SOURCE
                and (event.external_id or "").startswith(TRIAL_NIGHT_PREFIX))


def trial_night_filter():
    """Filter: only setup-wizard trial nights (manual source and the trial marker)."""
    return (Event.source == MANUAL_SOURCE) & Event.external_id.startswith(TRIAL_NIGHT_PREFIX)


def not_trial_night():
    """Filter: every night except setup-wizard trial nights (NULL-safe)."""
    return (
        (Event.source == None) | (Event.source != MANUAL_SOURCE)  # noqa: E711
        | (Event.external_id == None) | ~Event.external_id.startswith(TRIAL_NIGHT_PREFIX)  # noqa: E711
    )


def night_key(league_id: int, venue: str, day) -> str:
    """Stable identity of a check-in night, stored in ``Event.external_id``.

    Together with the unique ``(source, external_id)`` index it stops two
    simultaneous first check-ins from opening two nights.
    """
    digest = hashlib.sha256(normalize_venue(venue).encode("utf-8")).hexdigest()[:16]
    return f"{NIGHT_KEY_PREFIX}{league_id}:{day.isoformat()}:{digest}"


def find_quiz_night(db: Session, league_id: int, venue: str, day, only_without_results: bool = False,
                    manual_only: bool = True):
    """The quiz night of ``league_id`` at ``venue`` on ``day`` (a date), if any.

    Player check-ins create the night before the results arrive; the results
    form and the webhook then fill that same night instead of creating a
    second one. ``manual_only=False`` also finds nights imported by a webhook
    (used by the check-in, so players join the imported results).
    """
    start = datetime.combine(day, datetime.min.time())
    query = db.query(Event).filter(
        Event.league_id == league_id,
        Event.event_date >= start,
        Event.event_date < start + timedelta(days=1),
    )
    if manual_only:
        query = query.filter((Event.source == None) | (Event.source == MANUAL_SOURCE))  # noqa: E711
    # A cancelled night never takes check-ins or results; a night that happens
    # after all gets a fresh event (the cancelled one gave up its night key).
    query = query.filter((Event.status == None) | (Event.status != STATUS_CANCELLED))  # noqa: E711
    # A trial night from the setup wizard is never tonight's real night.
    query = query.filter(not_trial_night())
    candidates = query.order_by(Event.id).all()
    key = normalize_venue(venue)
    matches = [event for event in candidates if normalize_venue(event.location) == key]
    if only_without_results:
        matches = [event for event in matches if not event.results]
    # Prefer a night that already has results (e.g. imported by the webhook).
    matches.sort(key=lambda event: (0 if event.results else 1, event.id))
    return matches[0] if matches else None


def find_or_create_quiz_night(db: Session, league: League, venue: str, day, name: Optional[str] = None) -> Event:
    event = find_quiz_night(db, league.id, venue, day, manual_only=False)
    if event is not None:
        return event
    if league_frozen(league):
        raise LeagueFrozenError("league_frozen")
    key = night_key(league.id, venue, day)
    event = Event(
        league_id=league.id,
        name=(name or f"Quiz night {day.strftime('%d.%m.%Y')}")[:100],
        location=" ".join(venue.split())[:200],
        event_date=datetime.combine(day, datetime.min.time()),
        source=MANUAL_SOURCE,
        external_id=key,
    )
    try:
        with db.begin_nested():
            db.add(event)
            db.flush()
    except IntegrityError:
        # Another check-in opened the same night a moment ago.
        # Locking (current) read: on MySQL REPEATABLE READ a plain SELECT would
        # still use the snapshot taken before the other request committed.
        existing = (
            db.query(Event)
            .filter(Event.source == MANUAL_SOURCE, Event.external_id == key)
            .with_for_update()
            .first()
        )
        if existing is None:
            raise
        return existing
    return event


def refresh_night_key(db: Session, event: Event) -> None:
    """Keep a check-in night's key in step after its league, venue or date was edited."""
    if not (event.external_id or "").startswith(NIGHT_KEY_PREFIX) or event.event_date is None:
        return
    key = night_key(event.league_id, event.location or "", event.event_date.date())
    if key == event.external_id:
        return
    taken = db.query(Event.id).filter(
        Event.source == event.source, Event.external_id == key, Event.id != event.id
    ).first()
    event.external_id = None if taken else key


def adoptable_checkin_night(db: Session, league_id: int, venue: str, day) -> Optional[Event]:
    """A night opened by check-ins (no results yet) that a webhook delivery may take over."""
    event = find_quiz_night(db, league_id, venue, day, only_without_results=True)
    if event is not None and (event.external_id or "").startswith(NIGHT_KEY_PREFIX):
        return event
    return None
