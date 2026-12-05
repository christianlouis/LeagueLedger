#!/usr/bin/env python3
"""Public, read-only league data for other websites.

* ``GET /api/public/leagues`` - active leagues (name, slug).
* ``GET /api/public/leagues/{slug}/standings`` - team and player tables as JSON.
* ``GET /embed/leagues/{slug}`` - a small standalone HTML table meant for an
  ``<iframe>`` (e.g. the pub's WordPress site) or for printing.

Everything here is anonymous and read-only: no session is read and nothing is
written, so the JSON may be fetched from any origin (``Access-Control-Allow-Origin: *``
without credentials) and the widget may be framed by any site.
"""
import io
import zipfile
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from babel.dates import format_date
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from sqlalchemy.orm import Session

from ..calendar_feed import public_base_url
from ..db import SessionLocal
from ..i18n import request_language
from ..league_tables import build_tables, standings_window, tables_json
from ..models import League
from ..schedule import has_time, next_nights_json, upcoming_nights
from ..seasons import STAGE_FULL
from ..templates_config import templates

api_router = APIRouter()
embed_router = APIRouter()

MAX_LIMIT = 200
EMBED_DEFAULT_LIMIT = 20
WORDPRESS_PLUGIN_DIR = Path(__file__).resolve().parents[2] / "integrations" / "wordpress" / "leagueledger"
PUBLIC_CACHE = "public, max-age=60"
NEXT_NIGHTS_JSON = 5
NEXT_NIGHTS_EMBED = 3


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _public_headers() -> dict:
    return {
        "Access-Control-Allow-Origin": "*",
        "Cache-Control": PUBLIC_CACHE,
        "X-Content-Type-Options": "nosniff",
    }


def _league_by_slug(db: Session, slug: str) -> Optional[League]:
    return db.query(League).filter(League.slug == slug, League.is_active == True,  # noqa: E712
        League.pub_group_id.is_(None)).first()


def _calendar_url(request: Request, league: League) -> str:
    return f"{public_base_url(request)}/leagues/{quote(league.slug, safe='')}/calendar.ics"


def _timeframe(season: Optional[str], timeframe: Optional[str]) -> tuple:
    if season in ("all", "week", "month"):
        return season, None
    return (timeframe or "season"), season


@api_router.get("/leagues")
def list_public_leagues(db: Session = Depends(get_db)):
    leagues = db.query(League).filter(League.is_active == True,  # noqa: E712
        League.pub_group_id.is_(None)).order_by(League.name).all()
    return JSONResponse(
        {"leagues": [{"name": league.name, "slug": league.slug} for league in leagues]},
        headers=_public_headers(),
    )


@api_router.get("/leagues/{slug}/standings")
def public_standings(
    request: Request,
    slug: str,
    season: Optional[str] = Query(None, max_length=20),
    timeframe: Optional[str] = Query(None, pattern="^(season|week|month|all)$"),
    stage: str = Query(STAGE_FULL, pattern="^(full|halfway)$"),
    venue: Optional[str] = Query(None, max_length=200),
    limit: int = Query(MAX_LIMIT, ge=1, le=MAX_LIMIT),
    db: Session = Depends(get_db),
):
    league = _league_by_slug(db, slug)
    if league is None:
        return JSONResponse({"error": "unknown_league"}, status_code=404, headers=_public_headers())
    timeframe, season = _timeframe(season, timeframe)
    window = standings_window(db, league, timeframe, season, stage)
    data = tables_json(league, build_tables(db, league, window, venue=venue))
    data["teams"] = data["teams"][:limit]
    data["players"] = data["players"][:limit]
    data["seasons"] = [
        {"id": s.id, "name": s.name, "start_date": s.start_date.isoformat(), "end_date": s.end_date.isoformat()}
        for s in league.seasons
    ]
    data["next_nights"] = next_nights_json(upcoming_nights(db, league.id, venue=venue, limit=NEXT_NIGHTS_JSON))
    data["calendar_url"] = _calendar_url(request, league)
    return JSONResponse(data, headers=_public_headers())


@embed_router.get("/embed/leagues/{slug}", response_class=HTMLResponse)
def embed_standings(
    request: Request,
    slug: str,
    season: Optional[str] = Query(None, max_length=20),
    timeframe: Optional[str] = Query(None, pattern="^(season|week|month|all)$"),
    stage: str = Query(STAGE_FULL, pattern="^(full|halfway)$"),
    view: str = Query("both", pattern="^(teams|players|both)$"),
    venue: Optional[str] = Query(None, max_length=200),
    limit: Optional[int] = Query(None, ge=1, le=MAX_LIMIT),
    print_view: bool = Query(False, alias="print"),
    db: Session = Depends(get_db),
):
    league = _league_by_slug(db, slug)
    headers = {
        "Cache-Control": PUBLIC_CACHE,
        "Content-Security-Policy": "frame-ancestors *",
    }
    if league is None:
        return HTMLResponse("<p>Unknown league.</p>", status_code=404, headers=headers)
    if limit is None and not print_view:
        limit = EMBED_DEFAULT_LIMIT  # the printed table hangs on the pub wall: no cap
    timeframe, season = _timeframe(season, timeframe)
    window = standings_window(db, league, timeframe, season, stage)
    tables = build_tables(db, league, window, venue=venue,
                          include_teams=view in ("teams", "both"),
                          include_players=view in ("players", "both"))
    base = str(request.base_url).rstrip("/")
    lang = request_language(request)
    next_nights = [
        {"label": format_date(night.event_date.date(), "EEE, dd.MM.yyyy", locale=lang),
         "time": night.event_date.strftime("%H:%M") if has_time(night) else None,
         "venue": night.location, "name": night.name}
        for night in upcoming_nights(db, league.id, venue=venue, limit=NEXT_NIGHTS_EMBED)
    ]
    response = templates.TemplateResponse(
        "embed/standings.html",
        {
            "request": request,
            "league": league,
            "window": window,
            "teams": tables["teams"][:limit],
            "players": tables["players"][:limit],
            "view": view,
            "venue": tables["selected_venue"],
            "print_view": print_view,
            "placement_table": tables["placement_table"],
<<<<<<< HEAD
            "leaderboard_url": f"{str(request.base_url).rstrip('/')}/leagues/{league.slug}",
=======
            "leaderboard_url": f"{base}/leaderboard/?league_id={league.id}",
            "next_nights": next_nights,
            "calendar_url": _calendar_url(request, league),
>>>>>>> 2776840 (Plan quiz nights in advance and publish them as an ICS feed (#213))
        },
    )
    response.headers.update(headers)
    return response


@embed_router.get("/integrations/wordpress/leagueledger.zip")
def wordpress_plugin_zip():
    """The WordPress plugin as an installable zip (Plugins > Add New > Upload)."""
    files = sorted(p for p in WORDPRESS_PLUGIN_DIR.glob("*") if p.is_file()) if WORDPRESS_PLUGIN_DIR.is_dir() else []
    if not files:
        return Response("Plugin not available.", status_code=404, media_type="text/plain")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in files:
            archive.write(path, arcname=f"leagueledger/{path.name}")
    return Response(
        buffer.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="leagueledger-wordpress.zip"',
                 "Cache-Control": PUBLIC_CACHE},
    )
