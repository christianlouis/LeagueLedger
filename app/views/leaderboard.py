#!/usr/bin/env python3
"""
Leaderboard views: team table and individual player table, per season.
"""
from datetime import timedelta
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.orm import Session, selectinload

from ..csv_export import can_export_night, csv_response, night_csv
from ..db import SessionLocal
from ..league_context import scoped_active_leagues, scoped_selected_league
from .. import tenant
from ..league_tables import build_tables, standings_window
from ..ranks import league_ranks
from ..i18n import request_language
from ..models import Event, EventResult, User
from .. import night_answers
from ..night_report import (
    night_card,
    night_rows,
    round_comparison,
    share_filename,
    share_text,
    table_movement,
    venue_brand,
)
from ..share_image import FORMATS, Brand, render_night
from ..quiz_results import STATUS_DRAFT, can_edit_event, recent_result_events
from ..seasons import STAGE_FULL, STAGE_HALFWAY, halfway_date
from ..templates_config import templates
from .leagues import legacy_leaderboard_redirect

router = APIRouter()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@router.get("/", response_class=HTMLResponse)
async def show_leaderboard(
    request: Request,
    timeframe: str = Query("season", pattern="^(season|week|month|all)$"),
    league_id: int = Query(None),
    venue: str = Query(None),
    season: str = Query(None, max_length=20),
    stage: str = Query(STAGE_FULL, pattern="^(full|halfway)$"),
    view: str = Query("teams", pattern="^(teams|players)$"),
    db: Session = Depends(get_db)
):
    """Show the league table (teams) or the individual player table."""
    legacy = legacy_leaderboard_redirect(db, request)
    if legacy is not None:
        return legacy
    user = None
    user_id = request.session.get("user_id")
    if user_id:
        user = db.get(User, user_id)

    if season in ("all", "week", "month"):
        timeframe, season = season, None
    # In a pub's bubble the table shows that pub's leagues only (app/tenant.py).
    selected_league = scoped_selected_league(db, league_id, user_id)
    leagues = scoped_active_leagues(db)

    window = standings_window(db, selected_league, timeframe, season, stage)
    tables = build_tables(db, selected_league, window, venue=venue)
    ranked_teams = tables["teams"]
    if timeframe == "season" and window.season is None:
        timeframe = "all"

    if window.season is not None:
        time_label = window.season.name
    elif timeframe == "week":
        time_label = "This Week"
    elif timeframe == "month":
        time_label = "This Month"
    else:
        time_label = "All Time"

    table = tables["placement_table"]
    placement_summary = ", ".join(f"{place}. {points}" for place, points in enumerate(table, start=1))
    podium = ranked_teams if view == "teams" else tables["players"]
    top_teams = (podium[:3] + [None, None, None])[:3]

    params = {
        "league_id": selected_league.id,
        "season": (window.season.id if window.season is not None else timeframe),
        "stage": window.stage,
        "view": view,
    }
    if tables["selected_venue"]:
        params["venue"] = tables["selected_venue"]

    def url_with(**overrides):
        merged = {**params, **overrides}
        return "/leaderboard/?" + urlencode({k: v for k, v in merged.items() if v not in (None, "")})

    return templates.TemplateResponse(
        "leaderboard.html",
        {
            "request": request,
            "teams": ranked_teams,
            "guests": tables["guests"],
            "ranks": league_ranks(db, selected_league) if view == "teams" else {},
            "players": tables["players"],
            "view": view,
            "top_teams": top_teams,
            "timeframe": timeframe,
            "time_label": time_label,
            "leagues": leagues,
            "selected_league": selected_league,
            "venues": tables["venues"],
            "selected_venue": tables["selected_venue"],
            "seasons": tables["seasons"],
            "window": window,
            "stage": window.stage,
            "recent_events": recent_result_events(db, selected_league.id, venue=tables["selected_venue"]),
            "placement_table": table,
            "placement_summary": placement_summary,
            "qr_points_tiebreaker": bool(selected_league.qr_points_tiebreaker),
            "user": user,
            "url_with": url_with,
            "halfway_end": window.label_end if window.stage == STAGE_HALFWAY else (
                halfway_date(window.season) if window.season is not None else None),
            "embed_query": urlencode({k: v for k, v in params.items() if k != "league_id"}),
        }
    )


@router.get("/nights/{event_id}", response_class=HTMLResponse)
async def show_night(request: Request, event_id: int, db: Session = Depends(get_db)):
    """One quiz night: placements, rounds, table movement and a WhatsApp text.

    Drafts are only shown to the people who may edit them, as a preview.
    """
    user_id = request.session.get("user_id")
    user = db.get(User, user_id) if user_id else None
    event = db.get(Event, event_id, options=[selectinload(Event.results).joinedload(EventResult.team)])
    if event is None or not event.results:
        return Response(status_code=404)
    is_draft = event.status == STATUS_DRAFT
    if is_draft and not can_edit_event(db, user, event):
        return Response(status_code=404)
    tenant.enter_league(request, event.league, db=db, user=user)
    rows = night_rows(event)
    rounds = max((len(row["rounds"]) for row in rows), default=0)
    comparison = round_comparison(rows, rounds)
    movement = table_movement(db, event) if not is_draft else {"season": None, "teams": {}}
    answers_state = night_answers.access_state(db, user, event)
    base = str(request.base_url).rstrip("/")
    league = event.league
    table_url = (f"{base}/leagues/{league.slug}" if league is not None and league.slug and league.is_active
                 else f"{base}/leaderboard/?league_id={event.league_id}")
    return templates.TemplateResponse(
        "night.html",
        {"request": request, "user": user, "event": event, "rows": rows, "movement": movement,
         "rounds": rounds, "comparison": comparison,
         "answers_state": answers_state,
         "answers_days_left": night_answers.days_left(event) if answers_state == night_answers.OK else None,
         "has_tiebreak": any(row["tiebreak"] is not None for row in rows),
         "is_draft": is_draft, "table_url": table_url,
         "share_text": share_text(event, rows, f"{base}/leaderboard/nights/{event.id}",
                                  lang=request_language(request)),
         "image_lang": request_language(request), "page_url": f"{base}/leaderboard/nights/{event.id}",
         "can_export": can_export_night(db, user, event)},
    )


@router.get("/nights/{event_id}/answers", response_class=HTMLResponse)
async def night_answers_page(request: Request, event_id: int, db: Session = Depends(get_db)):
    """Questions and answers of a night (#228), fetched live from Quizarium.

    Only for players checked in to that night, for 14 days. Nothing is stored
    in LeagueLedger; every other visitor gets a friendly hint instead.
    """
    event = db.get(Event, event_id, options=[selectinload(Event.results)])
    if event is None or not event.results:
        return Response(status_code=404)
    user_id = request.session.get("user_id")
    user = db.get(User, user_id) if user_id else None
    if event.status == STATUS_DRAFT and not can_edit_event(db, user, event):
        return Response(status_code=404)  # like the night page: drafts don't exist for others
    state = night_answers.access_state(db, user, event)
    lang = request_language(request)
    answers = None
    error = None
    if state == night_answers.OK:
        try:
            answers = await run_in_threadpool(night_answers.fetch_night_answers, event.external_id, lang)
        except night_answers.NightAnswersUnavailable as exc:
            error = exc.reason
    response = templates.TemplateResponse(
        "night_answers.html",
        {"request": request, "user": user, "event": event, "state": state, "answers": answers, "error": error,
         "days_left": night_answers.days_left(event) if state == night_answers.OK else None,
         "access_until": night_answers.access_until(event) - timedelta(days=1),
         "login_url": "/auth/login?next=" + quote(f"/leaderboard/nights/{event.id}/answers", safe="")},
    )
    # Sold questions: never cache them in shared caches, never index them.
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


@router.get("/nights/{event_id}/export.csv")
async def night_export_csv(request: Request, event_id: int, db: Session = Depends(get_db)):
    """One night's results as CSV (#225): quizmasters and publicans of the venue, admins."""
    event = db.get(Event, event_id, options=[selectinload(Event.results).joinedload(EventResult.team)])
    if event is None or not event.results:
        return Response(status_code=404)
    user_id = request.session.get("user_id")
    user = db.get(User, user_id) if user_id else None
    if event.status == STATUS_DRAFT and not can_edit_event(db, user, event):
        return Response(status_code=404)  # like the night page: drafts don't exist for others
    if not can_export_night(db, user, event):
        return Response(status_code=403)
    content, filename = night_csv(event, request_language(request))
    return csv_response(content, filename)


@router.get("/nights/{event_id}/share-{fmt}.png")
async def night_share_image(request: Request, event_id: int, fmt: str, download: bool = False,
                            db: Session = Depends(get_db)):
    """The winners of a night as a PNG for Instagram, Facebook or WhatsApp.

    Same visibility as the night page: published nights are public, drafts
    only render for the people who may edit them. Shows team names and quiz
    points only, never players.
    """
    if fmt not in FORMATS:
        return Response(status_code=404)
    event = db.get(Event, event_id, options=[selectinload(Event.results).joinedload(EventResult.team)])
    if event is None or not event.results:
        return Response(status_code=404)
    user_id = request.session.get("user_id")
    user = db.get(User, user_id) if user_id else None
    is_draft = event.status == STATUS_DRAFT
    if is_draft and not can_edit_event(db, user, event):
        return Response(status_code=404)
    explicit_lang = request.query_params.get("lang")
    lang = "en" if (explicit_lang or request_language(request)) == "en" else "de"
    card = night_card(event, night_rows(event), host=request.url.hostname)
    brand = Brand.from_venue(venue_brand(db, event.league_id, event.location))
    png = await run_in_threadpool(render_night, card, brand, fmt, lang)
    # Without ?lang= the labels follow the session/Accept-Language, so shared
    # caches must not reuse the image across visitors.
    if is_draft:
        cache = "private, no-store"
    else:
        cache = "public, max-age=300" if explicit_lang in ("de", "en") else "private, max-age=300"
    headers = {"Cache-Control": cache, "Vary": "Accept-Language, Cookie"}
    if download:
        headers["Content-Disposition"] = f'attachment; filename="{share_filename(event, fmt)}"'
    return Response(content=png, media_type="image/png", headers=headers)
