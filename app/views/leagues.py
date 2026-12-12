#!/usr/bin/env python3
"""Public league page: ``/leagues/{slug}`` (#212).

One shareable address per league, e.g. ``/leagues/irish-rover``: season table,
halfway table (once the halfway date has passed), player table, the latest
quiz nights and the next planned dates, in the colours of the league's pub.
Read-only and anonymous; only published nights count, like everywhere else.

``/leagues/{slug}/tv`` (#224) is the same league for the TV in the pub: a
fullscreen 16:9 page without navbar that rotates between the season table, the
latest night, the next dates and a QR code to the league page. It polls
``/leagues/{slug}/tv.json`` and reloads itself when something changed. Team
names only, no player data.
"""
import hashlib
import io
import json
import re
from datetime import datetime
from typing import Optional

import qrcode
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from .. import localtime, tenant
from ..calendar_feed import public_base_url
from ..csv_export import can_export_league, csv_response, players_csv, season_csv
from ..db import SessionLocal
from ..i18n import request_language
from ..league_tables import build_tables, standings_window
from ..models import Event, League, User, VenueBrand
from ..night_report import venue_brand
from ..quiz_results import (
    STATUS_PLANNED,
    event_placements,
    league_venues,
    not_trial_night,
    placement_table,
    recent_result_events,
)
from ..ranks import league_tiers
from ..seasons import STAGE_FULL, STAGE_HALFWAY, halfway_date
from ..showcase import date_label, local_today, time_label
from ..templates_config import templates

router = APIRouter()

COLOUR = re.compile(r"#[0-9a-fA-F]{6}")
RECENT_NIGHTS = 5
UPCOMING_NIGHTS = 5
TV_INTERVAL_DEFAULT = 20  # seconds per slide
TV_INTERVAL_MIN = 8
TV_INTERVAL_MAX = 120
TV_TABLE_ROWS = 10
TV_RESULT_ROWS = 10
TV_NEXT_NIGHTS = 3


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def league_by_slug(db: Session, slug: str) -> Optional[League]:
    return db.query(League).filter(League.slug == slug.lower(), League.is_active == True).first()


def league_url(league: League) -> str:
    return f"/leagues/{league.slug}"


def league_brand(db: Session, league: League) -> Optional[VenueBrand]:
    """The look of the league's pub: the linked pub's venue, else the only venue."""
    pub = getattr(league, "pub", None)
    if pub is not None:
        brand = venue_brand(db, league.id, pub.name)
        if brand is not None:
            return brand
    brands = db.query(VenueBrand).filter(VenueBrand.league_id == league.id).all()
    if len(brands) == 1:
        return brands[0]
    venues = league_venues(db, league.id)
    return venue_brand(db, league.id, venues[0]) if len(venues) == 1 else None


def _colour(value: Optional[str], default: str) -> str:
    return value if value and COLOUR.fullmatch(value) else default


def upcoming_nights(db: Session, league: League, limit: int = UPCOMING_NIGHTS):
    """Planned nights from today on (pub time, Europe/Berlin) that have no result yet."""
    today = datetime.combine(local_today(), datetime.min.time())
    return (
        db.query(Event)
        .filter(Event.league_id == league.id, Event.event_date >= today, ~Event.results.any())
        # Only nights of the season plan; drafts (e.g. a setup-wizard trial night) stay hidden.
        .filter(Event.status == STATUS_PLANNED, not_trial_night())
        .order_by(Event.event_date, Event.id)
        .limit(limit)
        .all()
    )


@router.get("/{slug}", response_class=HTMLResponse)
def league_page(
    request: Request,
    slug: str,
    season: Optional[str] = Query(None, max_length=20),
    db: Session = Depends(get_db),
):
    league = league_by_slug(db, slug)
    if league is None:
        return Response(status_code=404)
    user_id = request.session.get("user_id")
    user = db.get(User, user_id) if user_id else None
    tenant.enter_league(request, league, db=db, user=user)

    window = standings_window(db, league, "season", season, STAGE_FULL)
    tables = build_tables(db, league, window)
    halfway = None
    if window.season is not None:
        halfway_end = halfway_date(window.season)
        if halfway_end < localtime.local_today() and halfway_end < window.season.end_date:
            halfway_window = standings_window(db, league, "season", window.season.id, STAGE_HALFWAY)
            halfway = {
                "end": halfway_end,
                "teams": build_tables(db, league, halfway_window, include_players=False)["teams"],
            }

    recent = recent_result_events(db, league.id, limit=RECENT_NIGHTS)
    brand = league_brand(db, league)
    base = str(request.base_url).rstrip("/")
    og_image = None
    if recent:
        og_image = f"{base}/leaderboard/nights/{recent[0].id}/share-square.png?lang={request_language(request)}"
    elif brand is not None and brand.logo_png is not None:
        og_image = f"{base}{league_url(league)}/logo.png"

    winners = {}
    for event in recent:
        winners[event.id] = ", ".join(
            result.team.name for result, placement, _ in event_placements(event) if placement == 1 and result.team
        )

    return templates.TemplateResponse(
        "league.html",
        {
            "request": request,
            "user": user,
            "league": league,
            "window": window,
            "teams": tables["teams"],
            "guests": tables["guests"],
            "tiers": league_tiers(league),
            "players": tables["players"],
            "seasons": tables["seasons"],
            "halfway": halfway,
            "recent": recent,
            "winners": winners,
            "upcoming": upcoming_nights(db, league),
            "placement_table": placement_table(league),
            "brand_bg": _colour(brand.background_color if brand else None, "#123c30"),
            "brand_accent": _colour(brand.accent_color if brand else None, "#f5c067"),
            "has_logo": brand is not None and brand.logo_png is not None,
            "page_url": f"{base}{league_url(league)}",
            "og_image": og_image,
            "can_export": can_export_league(db, user, league),
        },
    )


def _league_export(request: Request, slug: str, season: Optional[str], db: Session, build):
    league = league_by_slug(db, slug)
    if league is None:
        return Response(status_code=404)
    user_id = request.session.get("user_id")
    user = db.get(User, user_id) if user_id else None
    if not can_export_league(db, user, league):
        return Response(status_code=403)
    content, filename = build(db, league, season, request_language(request))
    return csv_response(content, filename)


@router.get("/{slug}/export/table.csv")
def league_table_csv(request: Request, slug: str, season: Optional[str] = Query(None, max_length=20),
                     db: Session = Depends(get_db)):
    """Season table as CSV (#225): quizmasters, publicans of the league and admins."""
    return _league_export(request, slug, season, db, season_csv)


@router.get("/{slug}/export/players.csv")
def league_players_csv(request: Request, slug: str, season: Optional[str] = Query(None, max_length=20),
                       db: Session = Depends(get_db)):
    """Player table as CSV (#225), with the same names and hidden players as the public table."""
    return _league_export(request, slug, season, db, players_csv)


@router.get("/{slug}/logo.png")
def league_logo(slug: str, db: Session = Depends(get_db)):
    league = league_by_slug(db, slug)
    brand = league_brand(db, league) if league is not None else None
    if brand is None or brand.logo_png is None:
        return Response(status_code=404)
    return Response(content=brand.logo_png, media_type="image/png",
                    headers={"Cache-Control": "public, max-age=3600"})


# --------------------------------------------------------------------------- #
# Pub TV (#224)
# --------------------------------------------------------------------------- #

def tv_interval(value: Optional[str]) -> int:
    """Seconds per slide from ``?interval=``, clamped to a sensible range."""
    try:
        seconds = int(value) if value is not None else TV_INTERVAL_DEFAULT
    except (TypeError, ValueError):
        seconds = TV_INTERVAL_DEFAULT
    return max(TV_INTERVAL_MIN, min(TV_INTERVAL_MAX, seconds))


def _number(value) -> str:
    value = float(value or 0)
    return str(int(value)) if value.is_integer() else f"{value:.1f}".rstrip("0").rstrip(".")


def tv_data(db: Session, league: League, lang: str) -> dict:
    """What the pub TV shows: team names and points only, never players."""
    window = standings_window(db, league, "season", None, STAGE_FULL)
    teams = build_tables(db, league, window, include_players=False)["teams"]
    table = [
        {"rank": entry["rank"], "name": entry["name"], "league_points": _number(entry["league_points"]),
         "quiz_nights": entry["quiz_nights"]}
        for entry in teams[:TV_TABLE_ROWS]
    ]

    latest = None
    recent = recent_result_events(db, league.id, limit=1)
    if recent:
        event = recent[0]
        rows = sorted(
            ((placement, result.team.name if result.team else "", result.points, points)
             for result, placement, points in event_placements(event)),
            key=lambda row: (row[0], -float(row[2] or 0), row[1].casefold()),
        )
        latest = {
            "name": event.name,
            "date": date_label(event, lang),
            "venue": event.location,
            "rows": [{"placement": placement, "name": name, "quiz_points": _number(quiz),
                      "league_points": _number(points)}
                     for placement, name, quiz, points in rows[:TV_RESULT_ROWS]],
        }

    upcoming = [
        {"name": event.name, "date": date_label(event, lang), "time": time_label(event, lang),
         "venue": event.location}
        for event in upcoming_nights(db, league, limit=TV_NEXT_NIGHTS)
    ]
    return {
        "season": window.season.name if window.season is not None else None,
        "table": table,
        "latest": latest,
        "upcoming": upcoming,
    }


def tv_version(data: dict) -> str:
    """Changes whenever anything on the TV would change."""
    raw = json.dumps(data, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


@router.get("/{slug}/tv", response_class=HTMLResponse)
def league_tv(request: Request, slug: str, interval: Optional[str] = Query(None, max_length=6),
              db: Session = Depends(get_db)):
    league = league_by_slug(db, slug)
    if league is None:
        return Response(status_code=404)
    lang = request_language(request)
    data = tv_data(db, league, lang)
    brand = league_brand(db, league)
    response = templates.TemplateResponse(
        "league_tv.html",
        {
            "request": request,
            "league": league,
            "lang": lang,
            "data": data,
            "version": tv_version(data),
            "interval": tv_interval(interval),
            "brand_bg": _colour(brand.background_color if brand else None, "#123c30"),
            "brand_accent": _colour(brand.accent_color if brand else None, "#f5c067"),
            "has_logo": brand is not None and brand.logo_png is not None,
            "page_url": f"{public_base_url(request)}{league_url(league)}",
        },
    )
    response.headers["X-Robots-Tag"] = "noindex"
    return response


@router.get("/{slug}/tv.json")
def league_tv_json(request: Request, slug: str, db: Session = Depends(get_db)):
    league = league_by_slug(db, slug)
    if league is None:
        return Response(status_code=404)
    data = tv_data(db, league, request_language(request))
    return JSONResponse({"version": tv_version(data)}, headers={"Cache-Control": "no-store"})


@router.get("/{slug}/tv/qr.png")
def league_tv_qr(request: Request, slug: str, db: Session = Depends(get_db)):
    league = league_by_slug(db, slug)
    if league is None:
        return Response(status_code=404)
    image = qrcode.make(f"{public_base_url(request)}{league_url(league)}", box_size=12, border=2)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return Response(content=buffer.getvalue(), media_type="image/png",
                    headers={"Cache-Control": "public, max-age=86400"})


def legacy_leaderboard_redirect(db: Session, request: Request) -> Optional[RedirectResponse]:
    """``/leaderboard/?league_id=N`` with nothing else selected now lives at ``/leagues/<slug>``."""
    params = request.query_params
    if set(params.keys()) != {"league_id"}:
        return None
    try:
        league = db.get(League, int(params["league_id"]))
    except (TypeError, ValueError):
        return None
    if league is None or not league.slug or not league.is_active:
        return None
    return RedirectResponse(league_url(league), status_code=301)
