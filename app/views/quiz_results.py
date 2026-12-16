#!/usr/bin/env python3
"""Inbound, HMAC-signed quiz result webhook (issue #187).

Contract: docs/integrations/quiz-results-webhook.md
"""
import json
import logging
from datetime import date as date_type
from datetime import datetime, timedelta
from typing import List, Optional

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError, field_validator
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import sheet_codes
from ..base_url import public_base_url
from ..db import SessionLocal
from ..models import Event, League, Season, User
from ..outbound_webhooks import notify_night_change
from ..pubs import league_frozen
from ..quiz_results import (
    SIGNATURE_HEADER,
    STATUS_PUBLISHED,
    TIMESTAMP_HEADER,
    ResultRow,
    ResultValidationError,
    adoptable_checkin_night,
    configured_secrets,
    event_placements,
    normalize_venue,
    payload_fingerprint,
    replace_results,
    verify_signature,
)
from ..schedule import clean_quiz_set, has_time, upcoming_nights
from ..winner_cards import sync_card_expiry

logger = logging.getLogger(__name__)

router = APIRouter()

MAX_BODY_BYTES = 256 * 1024
MAX_RESULTS = 200


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


class QuizmasterPayload(BaseModel):
    name: Optional[str] = Field(default=None, max_length=100)
    email: Optional[str] = Field(default=None, max_length=100)


class TeamResultPayload(BaseModel):
    team_name: Optional[str] = Field(default=None, max_length=100)
    team_id: Optional[int] = None
    # Quiz points scored that night. LeagueLedger derives the placement from
    # them and books league points from the league's placement table.
    points: float = Field(ge=0)
    # Accepted for compatibility but ignored: placements follow ``points``.
    rank: Optional[int] = Field(default=None, ge=1)
    score: Optional[float] = None  # informational only
    # Optional player names for the individual table. Omit to leave the
    # night's players untouched; send [] to clear them.
    players: Optional[List[str]] = Field(default=None, max_length=20)
    # Optional points per round; when sent they must add up to ``points``.
    rounds: Optional[List[float]] = Field(default=None, max_length=20)
    # Optional estimate-question deviation; the smaller one wins a tie on points.
    tiebreak: Optional[float] = Field(default=None, ge=0)

    @field_validator("rounds")
    @classmethod
    def rounds_not_negative(cls, rounds):
        if rounds is not None and any(value < 0 for value in rounds):
            raise ValueError("round points must not be negative")
        return rounds

    @field_validator("players")
    @classmethod
    def player_names_short(cls, players):
        if players is not None:
            for name in players:
                if not isinstance(name, str) or len(name) > 100:
                    raise ValueError("player names must be strings of at most 100 characters")
        return players


class QuizResultsPayload(BaseModel):
    event_id: str = Field(min_length=1, max_length=120)
    source: str = Field(default="quizarium", min_length=1, max_length=30, pattern=r"^[a-z0-9_.-]+$")
    league: str = Field(min_length=1, max_length=120, description="League slug")
    venue: str = Field(min_length=1, max_length=200)
    name: str = Field(min_length=1, max_length=100)
    date: datetime
    description: Optional[str] = Field(default=None, max_length=2000)
    # Question set played, e.g. "117" (same set on several nights).
    quiz_set: Optional[str] = Field(default=None, max_length=40)
    quizmaster: Optional[QuizmasterPayload] = None
    results: List[TeamResultPayload] = Field(min_length=1, max_length=MAX_RESULTS)

    @field_validator("results")
    @classmethod
    def team_reference_required(cls, results):
        for result in results:
            if not (result.team_name and result.team_name.strip()) and not result.team_id:
                raise ValueError("each result needs team_name or team_id")
        return results

    @field_validator("source")
    @classmethod
    def manual_is_reserved(cls, value):
        if value == "manual":
            raise ValueError("source 'manual' is reserved for the quizmaster form")
        return value


def error(status: int, code: str, detail=None) -> JSONResponse:
    body = {"status": "error", "error": code}
    if detail is not None:
        body["detail"] = detail
    return JSONResponse(status_code=status, content=body)


def naive_local(value: datetime) -> datetime:
    """Store the venue's wall-clock time, like the rest of LeagueLedger does.

    Quiz nights are local events; the offset in the payload is dropped so that
    "2026-11-27T20:00:00+01:00" is shown as 20:00.
    """
    return value.replace(tzinfo=None)


@router.post("/v1/results")
async def receive_quiz_results(request: Request, db: Session = Depends(get_db)):
    secrets = configured_secrets()
    if not secrets:
        return error(503, "webhook_disabled")

    body = await request.body()
    if len(body) > MAX_BODY_BYTES:
        return error(413, "payload_too_large")

    signature_error = verify_signature(
        secrets,
        request.headers.get(TIMESTAMP_HEADER),
        request.headers.get(SIGNATURE_HEADER),
        body,
    )
    if signature_error:
        return error(401, signature_error)

    try:
        raw = json.loads(body)
        payload = QuizResultsPayload.model_validate(raw)
    except (ValueError, ValidationError) as exc:
        detail = exc.errors(include_url=False, include_context=False) if isinstance(exc, ValidationError) else None
        return error(422, "invalid_payload", json.loads(json.dumps(detail, default=str)) if detail else None)

    league = db.query(League).filter(League.slug == payload.league.lower(), League.is_active == True, League.pub_group_id.is_(None)).first()
    if not league:
        return error(422, "unknown_league")

    fingerprint = payload_fingerprint(payload.model_dump(mode="json"))
    event = (
        db.query(Event)
        .filter(Event.source == payload.source, Event.external_id == payload.event_id)
        .first()
    )
    if event and event.league_id != league.id:
        return error(409, "event_id_bound_to_other_league")
    if event and event.payload_hash == fingerprint:
        return _ok(200, "duplicate", event)

    quizmaster = payload.quizmaster or QuizmasterPayload()
    quizmaster_user = None
    if quizmaster.email:
        quizmaster_user = db.query(User).filter(func.lower(User.email) == quizmaster.email.strip().lower()).first()

    created = event is None
    if created and league_frozen(league):
        # The pub's subscription ended: its league stays readable, no new nights.
        return JSONResponse(status_code=403, content={"status": "frozen", "error": "league_frozen",
                                                      "league": league.slug})
    if created:
        # Players may have checked in before the results arrived: take over
        # that night so attendance and results share one event.
        event = adoptable_checkin_night(db, league.id, payload.venue, naive_local(payload.date).date())
        if event is not None:
            event.source = payload.source
            event.external_id = payload.event_id
        else:
            event = Event(source=payload.source, external_id=payload.event_id, league_id=league.id)
            db.add(event)
    event.name = payload.name
    event.description = payload.description
    event.quiz_set = clean_quiz_set(payload.quiz_set) or event.quiz_set
    event.location = payload.venue.strip()
    event.event_date = naive_local(payload.date)
    sync_card_expiry(db, event)
    event.quizmaster_name = quizmaster.name or (quizmaster_user.username if quizmaster_user else None)
    event.quizmaster_id = quizmaster_user.id if quizmaster_user else None
    event.payload_hash = fingerprint
    was_status = None if created else event.status
    event.status = STATUS_PUBLISHED

    rows = [
        ResultRow(
            team_name=(item.team_name or "").strip(),
            team_id=item.team_id,
            points=item.points,
            rank=item.rank,
            score=item.score,
            players=item.players,
            round_scores=item.rounds,
            tiebreak=item.tiebreak,
        )
        for item in payload.results
    ]
    try:
        db.flush()
        replace_results(db, event, league, rows)
        notify_night_change(db, event, was_status)
        db.commit()
    except ResultValidationError as exc:
        db.rollback()
        return error(422, "invalid_results", str(exc))
    except IntegrityError:
        # A concurrent delivery of the same event won the race.
        db.rollback()
        existing = (
            db.query(Event)
            .filter(Event.source == payload.source, Event.external_id == payload.event_id)
            .first()
        )
        if existing:
            return _ok(200, "duplicate", existing)
        raise

    db.refresh(event)
    logger.info("Booked %s results for %s:%s (%s)", len(rows), payload.source, payload.event_id,
                "created" if created else "updated")
    return _ok(201 if created else 200, "created" if created else "updated", event)


def _ok(status: int, state: str, event: Event) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={
            "status": state,
            "event_id": event.external_id,
            "leagueledger_event_id": event.id,
            "league": event.league.slug if event.league else None,
            "results": [
                {
                    "team_id": result.team_id,
                    "team_name": result.team.name if result.team else None,
                    "rank": placement,
                    "points": result.points,
                    "league_points": league_points,
                }
                for result, placement, league_points in event_placements(event)
            ],
        },
    )


# --------------------------------------------------------------------------- #
# Team card data for printed answer sheets (quizarium team card)               #
# --------------------------------------------------------------------------- #

TEAM_CARD_NIGHTS = 5


class TeamCardRequest(BaseModel):
    league: str = Field(min_length=1, max_length=120)
    venue: str = Field(min_length=1, max_length=200)
    date: date_type
    nights: int = Field(default=TEAM_CARD_NIGHTS, ge=1, le=10)


@router.post("/v1/team-card")
async def team_card(request: Request, db: Session = Depends(get_db)):
    """What the answer-sheet generator prints on the team card of one quiz night.

    Signed like the result webhook (same secret, same headers); read-only.
    Returns the check-in link (the generator appends each team's sheet code)
    and the next planned nights at the venue with their planned quizmaster.
    Contract: docs/integrations/team-card.md
    """
    secrets = configured_secrets()
    if not secrets:
        return error(503, "webhook_disabled")
    body = await request.body()
    if len(body) > 4096:
        return error(413, "payload_too_large")
    signature_error = verify_signature(secrets, request.headers.get(TIMESTAMP_HEADER),
                                       request.headers.get(SIGNATURE_HEADER), body)
    if signature_error:
        return error(401, signature_error)
    try:
        payload = TeamCardRequest.model_validate(json.loads(body))
    except (ValueError, ValidationError):
        return error(422, "invalid_payload")
    league = db.query(League).filter(League.slug == payload.league.lower(), League.is_active == True,
                                     League.pub_group_id.is_(None)).first()
    if league is None:
        return error(422, "unknown_league")
    day = payload.date
    # A league that plays in seasons prints the team card only for nights inside one
    # (e.g. no card in December before "Rover League 2027" starts).
    seasons = db.query(Season.start_date, Season.end_date).filter(Season.league_id == league.id).all()
    if seasons and not any(start <= day <= end for start, end in seasons):
        return error(409, "no_season")
    venue = " ".join(payload.venue.split())
    key = normalize_venue(venue)
    since = datetime.combine(day + timedelta(days=1), datetime.min.time())
    nights = [event for event in upcoming_nights(db, league.id, limit=None, since=since)
              if normalize_venue(event.location) == key][:payload.nights]
    base = public_base_url(request)
    return JSONResponse({
        "status": "ok",
        "league": {"slug": league.slug, "name": league.name},
        "venue": venue,
        "date": day.isoformat(),
        "checkin_url": base + sheet_codes.checkin_path(league, venue, day),
        "valid_until": sheet_codes.valid_until(day).isoformat(),
        "league_url": f"{base}/leagues/{league.slug}",
        "calendar_url": f"{base}/leagues/{league.slug}/calendar.ics",
        "schedule": [
            {
                "date": event.event_date.date().isoformat(),
                "time": event.event_date.strftime("%H:%M") if has_time(event) else None,
                "quizmaster": event.quizmaster_name or None,  # planned name only, never an account name
            }
            for event in nights
        ],
    })
