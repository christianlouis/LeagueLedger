#!/usr/bin/env python3
"""Public API v1 (#177): stable JSON for websites, apps and the MCP server.

Reads work without a key (public data only, 60 requests per minute and IP).
An API key (``Authorization: Bearer ll_...``, created on ``/quizmaster/api-keys``)
raises the limit and unlocks the write scopes of its league. See
``docs/integrations/public-api.md`` for the reference.

* ``GET  /api/v1/``                                   - index
* ``GET  /api/v1/me``                                 - the calling key (key required)
* ``GET  /api/v1/leagues``                            - visible leagues
* ``GET  /api/v1/leagues/{slug}``                     - league, seasons, venues, points
* ``GET  /api/v1/leagues/{slug}/standings``           - team, guest and player tables
* ``GET  /api/v1/leagues/{slug}/nights``              - upcoming or past nights
* ``GET  /api/v1/leagues/{slug}/nights/{id}``         - one night with results
* ``POST /api/v1/leagues/{slug}/nights``              - plan a night (``nights:write``)
* ``POST /api/v1/leagues/{slug}/nights/{id}/winner-cards`` - winner cards (``cards:write``)

Errors are ``{"error": "<code>"}`` with a fitting status (400, 401, 403, 404,
409, 422, 429). Rate limits are counted per app instance (see the docs).
"""
from datetime import date as Date
from datetime import time as Time
from typing import Optional

from fastapi import APIRouter, Body, Depends, FastAPI, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .. import admin_audit, api_keys, public_api
from ..calendar_feed import public_base_url
from ..db import SessionLocal
from ..models import ApiKey
from ..public_api import ApiError
from ..seasons import STAGE_FULL
from ..utils.rate_limit import RateLimiter

router = APIRouter()

API_VERSION = "v1"
ANON_PER_MINUTE = 60
KEY_PER_MINUTE = 600
BAD_KEY_PER_MINUTE = 20
anon_limiter = RateLimiter(max_requests=ANON_PER_MINUTE, window_seconds=60)
key_limiter = RateLimiter(max_requests=KEY_PER_MINUTE, window_seconds=60)
bad_key_limiter = RateLimiter(max_requests=BAD_KEY_PER_MINUTE, window_seconds=60)
PUBLIC_CACHE = "public, max-age=60"
DOCS_URL = "https://github.com/christianlouis/LeagueLedger/blob/main/docs/integrations/public-api.md"


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


class Caller:
    """Who is calling: an API key (``key``) or nobody (anonymous)."""

    def __init__(self, key: Optional[ApiKey]):
        self.key = key

    def require_key(self) -> ApiKey:
        if self.key is None:
            raise ApiError("key_required", 401)
        return self.key

    def check_league(self, league) -> None:
        """A key only ever speaks for its own league."""
        if self.key is not None and self.key.league_id != league.id:
            raise ApiError("key_league_mismatch", 403)


def caller(request: Request, response: Response, db: Session = Depends(get_db)) -> Caller:
    header = request.headers.get("authorization")
    key = None
    if header is not None:
        token = api_keys.bearer_token(header)
        key = api_keys.authenticate(db, token) if token else None
        if key is None:
            allowed, _, retry = bad_key_limiter.hit(f"ip:{_client_ip(request)}")
            if not allowed:
                raise ApiError("rate_limited", 429, retry_after=retry)
            raise ApiError("invalid_key", 401)
        db.commit()  # last_used_at
    if key is not None:
        allowed, remaining, retry = key_limiter.hit(f"key:{key.id}")
        limit = KEY_PER_MINUTE
    else:
        allowed, remaining, retry = anon_limiter.hit(f"ip:{_client_ip(request)}")
        limit = ANON_PER_MINUTE
    if not allowed:
        raise ApiError("rate_limited", 429, retry_after=retry, limit=limit)
    response.headers["X-RateLimit-Limit"] = str(limit)
    response.headers["X-RateLimit-Remaining"] = str(remaining)
    response.headers["Vary"] = "Authorization"
    if key is None:
        response.headers["Cache-Control"] = PUBLIC_CACHE
        response.headers["Access-Control-Allow-Origin"] = "*"
    else:
        response.headers["Cache-Control"] = "private, no-store"
    return Caller(key)


async def api_error_handler(request: Request, exc: ApiError) -> JSONResponse:
    headers = {"Cache-Control": "no-store"}
    if exc.status == 401:
        headers["WWW-Authenticate"] = 'Bearer realm="leagueledger"'
    if exc.status == 429:
        headers["Retry-After"] = str(exc.extra.get("retry_after", 60))
    if request.method == "GET" and not request.headers.get("authorization"):
        headers["Access-Control-Allow-Origin"] = "*"
    body = {"error": exc.code}
    if exc.extra.get("night") is not None:
        body["night"] = exc.extra["night"]
    return JSONResponse(body, status_code=exc.status, headers=headers)


def install(app: FastAPI, prefix: str = "/api/v1") -> None:
    """Mount the router and its JSON error handler on ``app``."""
    app.include_router(router, prefix=prefix, tags=["Public API v1"])
    app.add_exception_handler(ApiError, api_error_handler)


# --------------------------------------------------------------------------- #
# Reads
# --------------------------------------------------------------------------- #

@router.get("/")
def api_index(request: Request, who: Caller = Depends(caller)):
    base = public_base_url(request)
    return {
        "name": "LeagueLedger API",
        "version": API_VERSION,
        "docs": DOCS_URL,
        "openapi": f"{base}/openapi.json",
        "leagues": f"{base}/api/v1/leagues",
        "authenticated": who.key is not None,
    }


@router.get("/me")
def api_me(who: Caller = Depends(caller)):
    key = who.require_key()
    return {
        "key": {
            "name": key.name,
            "prefix": key.prefix,
            "scopes": list(key.scopes or []),
            "created_at": key.created_at.isoformat() if key.created_at else None,
            "expires_at": key.expires_at.isoformat() if key.expires_at else None,
        },
        "league": {"name": key.league.name, "slug": key.league.slug},
        "rate_limit_per_minute": KEY_PER_MINUTE,
    }


@router.get("/leagues")
def api_leagues(request: Request, who: Caller = Depends(caller), db: Session = Depends(get_db)):
    return public_api.list_leagues(db, public_base_url(request))


@router.get("/leagues/{slug}")
def api_league(request: Request, slug: str, who: Caller = Depends(caller), db: Session = Depends(get_db)):
    league = public_api.get_league(db, slug)
    who.check_league(league)
    return public_api.league_detail(db, league, public_base_url(request))


@router.get("/leagues/{slug}/standings")
def api_standings(
    slug: str,
    season: Optional[str] = Query(None, max_length=20),
    timeframe: Optional[str] = Query(None, pattern="^(season|week|month|all)$"),
    stage: str = Query(STAGE_FULL, pattern="^(full|halfway)$"),
    venue: Optional[str] = Query(None, max_length=200),
    limit: int = Query(public_api.MAX_LIMIT, ge=1, le=public_api.MAX_LIMIT),
    who: Caller = Depends(caller),
    db: Session = Depends(get_db),
):
    league = public_api.get_league(db, slug)
    who.check_league(league)
    return public_api.league_standings(db, league, timeframe or "season", season, stage, venue, limit)


@router.get("/leagues/{slug}/nights")
def api_nights(
    request: Request,
    slug: str,
    when: str = Query("upcoming", pattern="^(upcoming|past)$"),
    venue: Optional[str] = Query(None, max_length=200),
    limit: int = Query(20, ge=1, le=public_api.MAX_NIGHTS),
    offset: int = Query(0, ge=0, le=100_000),
    who: Caller = Depends(caller),
    db: Session = Depends(get_db),
):
    league = public_api.get_league(db, slug)
    who.check_league(league)
    return public_api.list_nights(db, league, when, venue, limit, offset, public_base_url(request))


@router.get("/leagues/{slug}/nights/{event_id}")
def api_night(request: Request, slug: str, event_id: int, who: Caller = Depends(caller),
              db: Session = Depends(get_db)):
    league = public_api.get_league(db, slug)
    who.check_league(league)
    return public_api.night_detail(db, league, event_id, public_base_url(request))


# --------------------------------------------------------------------------- #
# Writes (API key only)
# --------------------------------------------------------------------------- #

class NightIn(BaseModel):
    date: Date
    time: Optional[Time] = None
    name: str = Field(..., min_length=1, max_length=200)
    venue: Optional[str] = Field(None, max_length=200)
    quizmaster: Optional[str] = Field(None, max_length=100)


def _key_for(who: Caller, league, scope: str) -> ApiKey:
    key = who.require_key()
    who.check_league(league)
    if not api_keys.has_scope(key, scope):
        raise ApiError("missing_scope", 403, scope=scope)
    return key


@router.post("/leagues/{slug}/nights", status_code=201)
def api_create_night(request: Request, response: Response, slug: str, night: NightIn = Body(...),
                     who: Caller = Depends(caller), db: Session = Depends(get_db)):
    league = public_api.get_league(db, slug)
    key = _key_for(who, league, api_keys.SCOPE_NIGHTS_WRITE)
    venue = public_api.night_venue(league, night.venue)
    if not api_keys.key_allows(db, key, api_keys.SCOPE_NIGHTS_WRITE, venue=venue):
        raise ApiError("not_allowed", 403)
    data, created = public_api.create_night(
        db, league,
        public_api.NightRequest(venue=venue, day=night.date, start_time=night.time, name=night.name,
                                quizmaster=night.quizmaster),
        public_base_url(request),
    )
    if not created:
        db.rollback()
        raise ApiError("night_exists", 409, night=data)
    from ..models import Event

    event = db.get(Event, data["id"])
    admin_audit.audit(db, key.user, admin_audit.CREATE, event,
                      {**admin_audit.created(event), "api_key": [None, key.prefix]})
    db.commit()
    return data


@router.post("/leagues/{slug}/nights/{event_id}/winner-cards")
def api_winner_cards(request: Request, slug: str, event_id: int, who: Caller = Depends(caller),
                     db: Session = Depends(get_db)):
    from ..winner_cards import ensure_winner_cards

    league = public_api.get_league(db, slug)
    key = _key_for(who, league, api_keys.SCOPE_CARDS_WRITE)
    event = public_api.get_league_night(db, league, event_id)
    if not api_keys.key_allows(db, key, api_keys.SCOPE_CARDS_WRITE, event=event):
        raise ApiError("not_allowed", 403)
    cards = ensure_winner_cards(db, event)  # idempotent, commits
    base = public_base_url(request)
    return {
        "night": event.id,
        "cards": public_api.winner_cards_json(cards, base),
        "pdf_url": f"{base}/api/v1/leagues/{league.slug}/nights/{event.id}/winner-cards.pdf",
    }


@router.get("/leagues/{slug}/nights/{event_id}/winner-cards.pdf")
async def api_winner_cards_pdf(request: Request, slug: str, event_id: int, lang: str = Query("de", pattern="^(de|en)$"),
                               who: Caller = Depends(caller), db: Session = Depends(get_db)):
    """The night's cards as printable business cards (only cards that exist; POST creates them)."""
    from ..i18n import translate
    from ..night_report import venue_brand
    from ..share_image import Brand
    from ..winner_cards import event_cards, render_cards_pdf

    league = public_api.get_league(db, slug)
    key = _key_for(who, league, api_keys.SCOPE_CARDS_WRITE)
    event = public_api.get_league_night(db, league, event_id)
    if not api_keys.key_allows(db, key, api_keys.SCOPE_CARDS_WRITE, event=event):
        raise ApiError("not_allowed", 403)
    cards = event_cards(db, event)
    if not cards:
        raise ApiError("no_cards", 404)
    brand = Brand.from_venue(venue_brand(db, event.league_id, event.location))
    pdf = await run_in_threadpool(render_cards_pdf, event, cards, public_base_url(request),
                                  lambda message: translate(message, lang), brand)
    filename = f"winner-cards-{event.event_date.strftime('%Y-%m-%d')}-{event.id}.pdf"
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{filename}"', "Cache-Control": "no-store"})
