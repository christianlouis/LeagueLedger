#!/usr/bin/env python3
"""Public API v1 (#177): stable, versioned JSON for leagues, seasons, tables, nights and teams.

Contract and permissions: docs/integrations/public-api.md. The rules live in
``app.public_api`` (shared with the MCP server); this module only does HTTP:

* ``Authorization: Bearer llp_...`` (personal API token from /settings/api-tokens)
  is optional for reads and required for writes. The session cookie is never
  read here, so these routes are exempt from the cookie CSRF check.
* Every response carries ``X-RateLimit-*`` headers; over the limit: 429 with
  ``Retry-After``.
* Errors are ``{"error": "<code>", "detail": ...}`` with a fitting status.
"""
from __future__ import annotations

import logging
from datetime import date
from typing import Callable, Optional

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.orm import Session

from .. import public_api
from ..api_tokens import AuthError, authenticate, hit
from ..calendar_feed import public_base_url
from ..db import SessionLocal
from ..public_api import ApiError
from ..seasons import STAGE_FULL

logger = logging.getLogger(__name__)

router = APIRouter()

MAX_BODY_BYTES = 16 * 1024


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def client_ip(request: Request) -> str:
    # uvicorn --proxy-headers with FORWARDED_ALLOW_IPS sets this from X-Forwarded-For (Dockerfile).
    return request.client.host if request.client else "unknown"


def _headers(extra: Optional[dict] = None, public: bool = False) -> dict:
    headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
    if public:
        # Anonymous reads are public data: any website may fetch them (no cookies are used).
        headers["Access-Control-Allow-Origin"] = "*"
    headers.update(extra or {})
    return headers


def respond(request: Request, db: Session, operation: Callable, status: int = 200) -> JSONResponse:
    """Authenticate, count the request, run ``operation(principal, base_url)`` and wrap the result."""
    try:
        principal = authenticate(db, request.headers.get("authorization"))
    except AuthError as exc:
        return JSONResponse({"error": exc.code}, status_code=401,
                            headers=_headers({"WWW-Authenticate": 'Bearer realm="leagueledger", error="invalid_token"'}))
    rate = hit(db, principal.rate_bucket(client_ip(request)), principal.rate_limit())
    if not rate.allowed:
        return JSONResponse({"error": "rate_limited"}, status_code=429, headers=_headers(rate.headers()))
    try:
        data = operation(principal, public_base_url(request))
    except ApiError as exc:
        db.rollback()
        headers = rate.headers()
        if exc.status == 401:
            headers["WWW-Authenticate"] = 'Bearer realm="leagueledger"'
        return JSONResponse(exc.body(), status_code=exc.status, headers=_headers(headers))
    return JSONResponse(data, status_code=status,
                        headers=_headers(rate.headers(), public=not principal.authenticated))


async def read_json(request: Request, model):
    body = await request.body()
    if len(body) > MAX_BODY_BYTES:
        raise ApiError(413, "payload_too_large")
    try:
        return model.model_validate_json(body or b"{}")
    except ValidationError as exc:
        raise ApiError(422, "invalid_payload", exc.errors(include_url=False, include_context=False, include_input=False)) from None


# --------------------------------------------------------------------------- #
# Read
# --------------------------------------------------------------------------- #

@router.get("")
@router.get("/")
def api_index(request: Request, db: Session = Depends(get_db)):
    return respond(request, db, lambda principal, base: {
        "api": "leagueledger", "version": public_api.API_VERSION,
        "authenticated": principal.authenticated,
        "docs": "https://leagueledger.readthedocs.io/en/latest/integrations/public-api/",
    })


@router.get("/me")
def api_me(request: Request, db: Session = Depends(get_db)):
    return respond(request, db, lambda principal, base: public_api.whoami(principal))


@router.get("/leagues")
def api_leagues(request: Request, db: Session = Depends(get_db)):
    return respond(request, db, lambda principal, base: {"leagues": public_api.list_leagues(db, principal, base)})


@router.get("/leagues/{slug}")
def api_league(request: Request, slug: str, db: Session = Depends(get_db)):
    return respond(request, db, lambda principal, base: public_api.league_detail(db, principal, slug, base))


@router.get("/leagues/{slug}/seasons")
def api_seasons(request: Request, slug: str, db: Session = Depends(get_db)):
    return respond(request, db, lambda principal, base: {"seasons": public_api.list_seasons(db, principal, slug)})


@router.get("/leagues/{slug}/standings")
def api_standings(
    request: Request,
    slug: str,
    season: Optional[str] = Query(None, max_length=40),
    timeframe: Optional[str] = Query(None, max_length=10),
    stage: str = Query(STAGE_FULL, max_length=10),
    venue: Optional[str] = Query(None, max_length=200),
    limit: int = Query(public_api.MAX_LIMIT, ge=1, le=public_api.MAX_LIMIT),
    db: Session = Depends(get_db),
):
    return respond(request, db, lambda principal, base: public_api.standings(
        db, principal, slug, season=season, timeframe=timeframe, stage=stage, venue=venue, limit=limit))


@router.get("/leagues/{slug}/nights")
def api_nights(
    request: Request,
    slug: str,
    status: str = Query("published", max_length=20),
    since: Optional[str] = Query(None, alias="from", max_length=10),
    until: Optional[str] = Query(None, alias="to", max_length=10),
    limit: int = Query(public_api.DEFAULT_NIGHTS_LIMIT, ge=1, le=public_api.MAX_LIMIT),
    offset: int = Query(0, ge=0),
    results: bool = Query(False),
    db: Session = Depends(get_db),
):
    return respond(request, db, lambda principal, base: public_api.list_nights(
        db, principal, slug, base, status=status, since=since, until=until, limit=limit, offset=offset,
        with_results=results))


@router.get("/leagues/{slug}/teams")
def api_teams(request: Request, slug: str, db: Session = Depends(get_db)):
    return respond(request, db, lambda principal, base: public_api.list_teams(db, principal, slug, base))


@router.get("/nights/{night_id}")
def api_night(request: Request, night_id: int, db: Session = Depends(get_db)):
    return respond(request, db, lambda principal, base: public_api.night_detail(db, principal, night_id, base))


@router.get("/teams/{team_id}")
def api_team(request: Request, team_id: int, db: Session = Depends(get_db)):
    return respond(request, db, lambda principal, base: public_api.team_detail(db, principal, team_id, base))


# --------------------------------------------------------------------------- #
# Write (scope "write" + the user's role in that league/venue)
# --------------------------------------------------------------------------- #

class NightPayload(BaseModel):
    venue: str = Field(min_length=1, max_length=200)
    date: date
    time: Optional[str] = Field(default=None, pattern=r"^\d{2}:\d{2}$")
    name: Optional[str] = Field(default=None, max_length=100)
    quizmaster: Optional[str] = Field(default=None, max_length=100)


@router.post("/leagues/{slug}/nights")
async def api_create_night(request: Request, slug: str, db: Session = Depends(get_db)):
    try:
        payload = await read_json(request, NightPayload)
    except ApiError as exc:
        payload = exc

    def operation(principal, base):
        if isinstance(payload, ApiError):
            # Authentication and scope come first: an anonymous caller learns nothing from validation.
            public_api._require_write(principal)
            raise payload
        return public_api.create_night(db, principal, slug, base, payload.venue, payload.date,
                                       start_time=payload.time, name=payload.name, quizmaster=payload.quizmaster)

    return respond(request, db, operation, status=201)


@router.post("/nights/{night_id}/winner-cards")
def api_winner_cards(request: Request, night_id: int, db: Session = Depends(get_db)):
    return respond(request, db, lambda principal, base: public_api.winner_cards(db, principal, night_id, base))
