#!/usr/bin/env python3
"""
Admin UI for leagues: list, create, edit, archive/restore and (guarded) delete.

Permissions: every route requires the ``admin`` scope (``require_admin``), the
same check as the generic admin views in ``admin.py``.

State-changing routes are POST only and check a per-session CSRF token
(``admin_csrf_token``). This is deliberately small and local to this module;
other admin forms can adopt the same pattern via ``get_csrf_token`` /
``verify_csrf_token``.

Leagues that are referenced by teams, events, QR sets or QR codes are never
hard-deleted. They can be archived (``is_active = False``), which hides them
from public league selection while keeping all historic data intact.
"""
import hmac
import json
import re
import secrets
from datetime import datetime, time, timedelta
from typing import Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import admin_audit
from ..auth.permissions import require_admin
from ..db import get_db
from ..league_context import DEFAULT_LEAGUE_SLUG, slugify
from ..models import Event, EventResult, League, LeagueChange, QRCode, QRSet, Season, Team, VenueBrand
from ..quiz_results import (
    DEFAULT_PLACEMENT_POINTS,
    MAX_PLACEMENT_ENTRIES,
    parse_placement_points,
    placement_table,
    published_only,
)
from ..ranks import RankTierError, default_tiers, parse_rank_tiers, tiers_as_text
from ..seasons import SeasonValidationError, current_season, halfway_date, validate_season
from ..templates_config import templates

router = APIRouter()

NAME_MIN_LENGTH = 2
NAME_MAX_LENGTH = 100  # leagues.name is VARCHAR(100)
SLUG_MAX_LENGTH = 120  # leagues.slug is VARCHAR(120)
PUBLISHER_MAX_LENGTH = 100  # leagues.publisher_name is VARCHAR(100)
DESCRIPTION_MAX_LENGTH = 2000
SLUG_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

CSRF_SESSION_KEY = "admin_csrf_token"
FLASH_SESSION_KEY = "admin_leagues_flash"
LIST_URL = "/admin/leagues"


# --- CSRF (per-session token) -------------------------------------------------

def get_csrf_token(request: Request) -> str:
    """Return the session's admin CSRF token, creating it on first use."""
    token = request.session.get(CSRF_SESSION_KEY)
    if not token:
        token = secrets.token_urlsafe(32)
        request.session[CSRF_SESSION_KEY] = token
    return token


def verify_csrf_token(request: Request, submitted: Optional[str]) -> None:
    """Raise 403 unless ``submitted`` matches the session's CSRF token."""
    expected = request.session.get(CSRF_SESSION_KEY)
    if not expected or not submitted or not hmac.compare_digest(str(expected), str(submitted)):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid or missing CSRF token")


# --- Helpers ------------------------------------------------------------------

def _flash(request: Request, message: str, kind: str = "success") -> None:
    request.session[FLASH_SESSION_KEY] = {"message": message, "kind": kind}


def _pop_flash(request: Request) -> Optional[Dict[str, str]]:
    return request.session.pop(FLASH_SESSION_KEY, None)


def _redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url=url, status_code=status.HTTP_303_SEE_OTHER)


def _get_league_or_404(db: Session, league_id: int) -> League:
    league = db.query(League).filter(League.id == league_id).first()
    if not league:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="League not found")
    return league


def is_default_league(league: League) -> bool:
    return league.slug == DEFAULT_LEAGUE_SLUG


def league_usage(db: Session, league_id: int) -> Dict[str, int]:
    """Count the records that belong to a league."""
    return {
        "teams": db.query(func.count(Team.id)).filter(Team.league_id == league_id).scalar() or 0,
        "events": db.query(func.count(Event.id)).filter(Event.league_id == league_id).scalar() or 0,
        "qr_sets": db.query(func.count(QRSet.id)).filter(QRSet.league_id == league_id).scalar() or 0,
        "qr_codes": db.query(func.count(QRCode.id)).filter(QRCode.league_id == league_id).scalar() or 0,
    }


def _usage_by_league(db: Session) -> Dict[int, Dict[str, int]]:
    """Usage counts for all leagues with one grouped query per table."""
    usage: Dict[int, Dict[str, int]] = {}
    for key, model in (("teams", Team), ("events", Event), ("qr_sets", QRSet), ("qr_codes", QRCode)):
        rows = (
            db.query(model.league_id, func.count(model.id))
            .filter(model.league_id.isnot(None))
            .group_by(model.league_id)
            .all()
        )
        for league_id, count in rows:
            usage.setdefault(league_id, {"teams": 0, "events": 0, "qr_sets": 0, "qr_codes": 0})[key] = count
    return usage


def _clean(value: Optional[str]) -> str:
    return (value or "").strip()


def validate_league_form(
    db: Session,
    name: str,
    slug: str,
    description: str,
    publisher_name: str,
    league: Optional[League] = None,
) -> Dict[str, str]:
    """Validate submitted league fields. Returns ``{field: error}``; empty if valid.

    ``slug`` must already be normalised (lower-case, derived from the name when
    left empty).
    """
    errors: Dict[str, str] = {}
    current_id = league.id if league else None

    if len(name) < NAME_MIN_LENGTH:
        errors["name"] = f"Name must be at least {NAME_MIN_LENGTH} characters."
    elif len(name) > NAME_MAX_LENGTH:
        errors["name"] = f"Name must be at most {NAME_MAX_LENGTH} characters."
    else:
        query = db.query(League).filter(func.lower(League.name) == name.lower())
        if current_id is not None:
            query = query.filter(League.id != current_id)
        if query.first():
            errors["name"] = "A league with this name already exists."

    if league is not None and is_default_league(league) and slug != DEFAULT_LEAGUE_SLUG:
        errors["slug"] = "The slug of the default league cannot be changed."
    elif len(slug) > SLUG_MAX_LENGTH:
        errors["slug"] = f"Slug must be at most {SLUG_MAX_LENGTH} characters."
    elif not SLUG_PATTERN.match(slug):
        errors["slug"] = "Slug may only contain lower-case letters, digits and single hyphens."
    else:
        query = db.query(League).filter(League.slug == slug)
        if current_id is not None:
            query = query.filter(League.id != current_id)
        if query.first():
            errors["slug"] = "A league with this slug already exists."

    if len(description) > DESCRIPTION_MAX_LENGTH:
        errors["description"] = f"Description must be at most {DESCRIPTION_MAX_LENGTH} characters."
    if len(publisher_name) > PUBLISHER_MAX_LENGTH:
        errors["publisher_name"] = f"Publisher must be at most {PUBLISHER_MAX_LENGTH} characters."

    return errors


MAX_RESULT_ROUNDS = 12


def parse_result_rounds(value: Optional[str]):
    """``(rounds or None, error or None)`` for the score-sheet rounds field."""
    text = _clean(value)
    if not text or text == "0":
        return None, None
    try:
        rounds = int(text)
    except ValueError:
        return None, f"Enter a whole number from 0 to {MAX_RESULT_ROUNDS}."
    if rounds < 0 or rounds > MAX_RESULT_ROUNDS:
        return None, f"Enter a whole number from 0 to {MAX_RESULT_ROUNDS}."
    return rounds, None


MAX_GUEST_NIGHTS = 20


def parse_guest_min_nights(value: Optional[str]):
    """``(nights or None, error or None)``: empty, 0 or 1 = guest list off."""
    text = _clean(value)
    if not text or text in ("0", "1"):
        return None, None
    try:
        nights = int(text)
    except ValueError:
        return None, f"Enter a whole number from 0 to {MAX_GUEST_NIGHTS}."
    if nights < 0 or nights > MAX_GUEST_NIGHTS:
        return None, f"Enter a whole number from 0 to {MAX_GUEST_NIGHTS}."
    return nights, None


# --- Scoring rules (#222) ------------------------------------------------------

# One limit for the forms and the scoring engine (#299)
MAX_SCHEME_ENTRIES = MAX_PLACEMENT_ENTRIES
SCHEME_SPLIT = re.compile(r"[,;\s]+")


def scheme_text(table) -> str:
    """``[10, 8, 6]`` -> ``"10, 8, 6"`` (the form's input format)."""
    return ", ".join(str(value) for value in table)


def parse_points_scheme(value: Optional[str], current: Optional[List[float]] = None):
    """``(table or None, error code or None)`` for the placement points field.

    Input like ``"10, 8, 6, 5, 4, 3, 2, 1"`` (commas, semicolons or spaces).
    Entries must be whole numbers >= 0 that never increase, at most
    ``MAX_SCHEME_ENTRIES``. Empty means the default table and returns ``None``.
    ``current`` (the league's table) is accepted unchanged even if it was set
    elsewhere with decimals, so saving other fields never fails on it.
    """
    text = _clean(value)
    if not text:
        return None, None
    parts = [part for part in SCHEME_SPLIT.split(text) if part]
    if current is not None:
        try:
            if parse_placement_points(",".join(parts)) == list(current):
                return list(current), None
        except (TypeError, ValueError):
            pass
    if len(parts) > MAX_SCHEME_ENTRIES:
        return None, "too_many"
    table: List[int] = []
    for part in parts:
        if not re.fullmatch(r"[+-]?\d+", part):
            return None, "not_int"
        number = int(part)
        if number < 0:
            return None, "negative"
        if table and number > table[-1]:
            return None, "increasing"
        table.append(number)
    return table, None


def published_nights_this_season(db: Session, league: League) -> Tuple[int, Optional[Season]]:
    """Published quiz nights with results in the league's current season.

    Without seasons the tables show all time, so every published night counts.
    Points are recomputed for past seasons and all-time ranks too, so when the
    current season has no published night yet, earlier nights count instead.
    """
    season = current_season(db, league.id)
    query = (
        db.query(func.count(func.distinct(Event.id)))
        .join(EventResult, EventResult.event_id == Event.id)
        .filter(Event.league_id == league.id)
        .filter(published_only())
    )
    if season is not None:
        query = query.filter(
            Event.event_date >= datetime.combine(season.start_date, time.min),
            Event.event_date < datetime.combine(season.end_date + timedelta(days=1), time.min),
        )
        count = query.scalar() or 0
        if count:
            return count, season
        query = (
            db.query(func.count(func.distinct(Event.id)))
            .join(EventResult, EventResult.event_id == Event.id)
            .filter(Event.league_id == league.id)
            .filter(published_only())
        )
    return query.scalar() or 0, season


def _recent_changes(db: Session, league: Optional[League], limit: int = 10) -> List[LeagueChange]:
    if league is None:
        return []
    return (
        db.query(LeagueChange)
        .filter(LeagueChange.league_id == league.id)
        .order_by(LeagueChange.created_at.desc(), LeagueChange.id.desc())
        .limit(limit)
        .all()
    )


def _scoring_values(league: Optional[League]) -> Dict[str, str]:
    return {
        "placement_points": scheme_text(placement_table(league)),
        "qr_points_tiebreaker": "1" if league is not None and league.qr_points_tiebreaker else "0",
    }


def _parse_extras(rank_tiers: str, guest_min_nights: str, errors: Dict[str, str]):
    tiers = None
    try:
        tiers = parse_rank_tiers(rank_tiers)
    except RankTierError as exc:
        errors["rank_tiers"] = str(exc)
    guests, guests_error = parse_guest_min_nights(guest_min_nights)
    if guests_error:
        errors["guest_min_nights"] = guests_error
    return tiers, guests


def _form_response(
    request: Request,
    db: Session,
    *,
    league: Optional[League],
    values: Dict[str, str],
    errors: Optional[Dict[str, str]] = None,
    status_code: int = 200,
) -> HTMLResponse:
    published_nights, season = published_nights_this_season(db, league) if league else (0, None)
    return templates.TemplateResponse(
        "admin/leagues/form.html",
        {
            "request": request, "user": request.user,
            "league": league,
            "is_new": league is None,
            "is_default": bool(league and is_default_league(league)),
            "usage": league_usage(db, league.id) if league else None,
            "values": values,
            "errors": errors or {},
            "csrf_token": get_csrf_token(request),
            "seasons": list(league.seasons) if league else [],
            "flash": _pop_flash(request),
            "halfway_of": halfway_date,
            "base_url": str(request.base_url).rstrip("/"),
            "invite_panel": _invite_panel(request, db, league),
            "default_tiers": default_tiers(league),
            "default_scheme": scheme_text(DEFAULT_PLACEMENT_POINTS),
            "scheme_max": MAX_SCHEME_ENTRIES,
            "published_nights": published_nights,
            "current_season": season,
            "league_changes": _recent_changes(db, league),
            "limits": {
                "name_min": NAME_MIN_LENGTH,
                "name_max": NAME_MAX_LENGTH,
                "slug_max": SLUG_MAX_LENGTH,
                "publisher_max": PUBLISHER_MAX_LENGTH,
                "description_max": DESCRIPTION_MAX_LENGTH,
            },
        },
        status_code=status_code,
    )


def _invite_panel(request: Request, db: Session, league: Optional[League]):
    """E-mail invitations for league quizmasters and venue publicans (#214)."""
    if league is None:
        return None
    from ..models import User
    from .invitations import invitation_panel

    user = db.get(User, request.session.get("user_id") or 0)
    return invitation_panel(request, db, user, league=league, return_to=f"{LIST_URL}/{league.id}#invitations")


# --- Routes -------------------------------------------------------------------

@router.get("", response_class=HTMLResponse)
@require_admin()
async def list_leagues(request: Request, show: str = "all", db: Session = Depends(get_db)):
    query = db.query(League)
    if show == "active":
        query = query.filter(League.is_active == True)  # noqa: E712
    elif show == "archived":
        query = query.filter(League.is_active == False)  # noqa: E712
    else:
        show = "all"
    leagues: List[League] = query.order_by(League.is_active.desc(), League.name).all()
    usage = _usage_by_league(db)
    empty = {"teams": 0, "events": 0, "qr_sets": 0, "qr_codes": 0}

    return templates.TemplateResponse(
        "admin/leagues/list.html",
        {
            "request": request, "user": request.user,
            "leagues": leagues,
            "usage": {league.id: usage.get(league.id, empty) for league in leagues},
            "show": show,
            "flash": _pop_flash(request),
            "csrf_token": get_csrf_token(request),
            "default_slug": DEFAULT_LEAGUE_SLUG,
        },
    )


@router.get("/new", response_class=HTMLResponse)
@require_admin()
async def new_league_form(request: Request, db: Session = Depends(get_db)):
    values = {"name": "", "slug": "", "description": "", "publisher_name": "", "result_rounds": "",
              "rank_tiers": "", "guest_min_nights": "", **_scoring_values(None)}
    return _form_response(request, db, league=None, values=values)


@router.post("/new")
@require_admin()
async def create_league(
    request: Request,
    name: str = Form(""),
    slug: str = Form(""),
    description: str = Form(""),
    publisher_name: str = Form(""),
    result_rounds: str = Form(""),
    rank_tiers: str = Form(""),
    guest_min_nights: str = Form(""),
    placement_points: str = Form(""),
    qr_points_tiebreaker: str = Form("0"),
    csrf_token: str = Form(""),
    db: Session = Depends(get_db),
):
    verify_csrf_token(request, csrf_token)

    name = _clean(name)
    slug = _clean(slug).lower() or slugify(name)
    description = _clean(description)
    publisher_name = _clean(publisher_name)
    values = {"name": name, "slug": slug, "description": description, "publisher_name": publisher_name,
              "result_rounds": _clean(result_rounds), "rank_tiers": (rank_tiers or "").strip(),
              "guest_min_nights": _clean(guest_min_nights),
              "placement_points": _clean(placement_points),
              "qr_points_tiebreaker": "1" if qr_points_tiebreaker == "1" else "0"}

    errors = validate_league_form(db, name, slug, description, publisher_name)
    rounds, rounds_error = parse_result_rounds(result_rounds)
    if rounds_error:
        errors["result_rounds"] = rounds_error
    tiers, guests = _parse_extras(rank_tiers, guest_min_nights, errors)
    scheme, scheme_error = parse_points_scheme(placement_points)
    if scheme_error:
        errors["placement_points"] = scheme_error
    if errors:
        return _form_response(request, db, league=None, values=values, errors=errors, status_code=400)

    league = League(
        name=name,
        slug=slug,
        description=description or None,
        publisher_name=publisher_name or None,
        result_rounds=rounds,
        rank_tiers=tiers,
        guest_min_nights=guests,
        placement_points=None if scheme in (None, DEFAULT_PLACEMENT_POINTS) else scheme,
        qr_points_tiebreaker=values["qr_points_tiebreaker"] == "1",
        is_active=True,
    )
    db.add(league)
    try:
        db.flush()
        admin_audit.audit(db, request.user, admin_audit.CREATE, league, admin_audit.created(league))
        db.commit()
    except IntegrityError:
        db.rollback()
        errors = {"name": "A league with this name or slug already exists."}
        return _form_response(request, db, league=None, values=values, errors=errors, status_code=400)

    _flash(request, f"League \"{league.name}\" created.")
    return _redirect(LIST_URL)


@router.get("/{league_id:int}", response_class=HTMLResponse)
@require_admin()
async def edit_league_form(request: Request, league_id: int, db: Session = Depends(get_db)):
    league = _get_league_or_404(db, league_id)
    values = {
        "name": league.name or "",
        "slug": league.slug or "",
        "description": league.description or "",
        "publisher_name": league.publisher_name or "",
        "result_rounds": str(league.result_rounds) if league.result_rounds else "",
        "rank_tiers": tiers_as_text(league),
        "guest_min_nights": str(league.guest_min_nights) if league.guest_min_nights else "",
        **_scoring_values(league),
    }
    return _form_response(request, db, league=league, values=values)


@router.post("/{league_id:int}")
@require_admin()
async def update_league(
    request: Request,
    league_id: int,
    name: str = Form(""),
    slug: str = Form(""),
    description: str = Form(""),
    publisher_name: str = Form(""),
    result_rounds: str = Form(""),
    rank_tiers: str = Form(""),
    guest_min_nights: str = Form(""),
    placement_points: str = Form(""),
    qr_points_tiebreaker: str = Form("0"),
    confirm_scoring_change: str = Form(""),
    csrf_token: str = Form(""),
    db: Session = Depends(get_db),
):
    verify_csrf_token(request, csrf_token)
    league = _get_league_or_404(db, league_id)

    name = _clean(name)
    slug = _clean(slug).lower() or slugify(name)
    description = _clean(description)
    publisher_name = _clean(publisher_name)
    values = {"name": name, "slug": slug, "description": description, "publisher_name": publisher_name,
              "result_rounds": _clean(result_rounds), "rank_tiers": (rank_tiers or "").strip(),
              "guest_min_nights": _clean(guest_min_nights),
              "placement_points": _clean(placement_points),
              "qr_points_tiebreaker": "1" if qr_points_tiebreaker == "1" else "0"}

    errors = validate_league_form(db, name, slug, description, publisher_name, league=league)
    rounds, rounds_error = parse_result_rounds(result_rounds)
    if rounds_error:
        errors["result_rounds"] = rounds_error
    tiers, guests = _parse_extras(rank_tiers, guest_min_nights, errors)

    old_scheme = placement_table(league)
    scheme, scheme_error = parse_points_scheme(placement_points, current=old_scheme)
    if scheme_error:
        errors["placement_points"] = scheme_error
    new_scheme = scheme if scheme is not None else list(DEFAULT_PLACEMENT_POINTS)
    old_tiebreaker = bool(league.qr_points_tiebreaker)
    new_tiebreaker = values["qr_points_tiebreaker"] == "1"
    rule_changes = []
    if not scheme_error and new_scheme != old_scheme:
        rule_changes.append(("placement_points", json.dumps(old_scheme), json.dumps(new_scheme)))
    if new_tiebreaker != old_tiebreaker:
        rule_changes.append(("qr_points_tiebreaker", json.dumps(old_tiebreaker), json.dumps(new_tiebreaker)))
    published_nights = 0
    if rule_changes:
        # League points are recalculated from the placements on every request,
        # so a new table or tie rule also rewrites the nights already played.
        published_nights, _season = published_nights_this_season(db, league)
        if published_nights and confirm_scoring_change != "1":
            errors["confirm_scoring_change"] = "required"
    if errors:
        return _form_response(request, db, league=league, values=values, errors=errors, status_code=400)

    before = admin_audit.values(league)
    league.name = name
    league.slug = slug
    league.description = description or None
    league.publisher_name = publisher_name or None
    league.result_rounds = rounds
    league.rank_tiers = tiers
    league.guest_min_nights = guests
    if not scheme_error and new_scheme != old_scheme:
        league.placement_points = None if new_scheme == DEFAULT_PLACEMENT_POINTS else new_scheme
    league.qr_points_tiebreaker = new_tiebreaker
    user_id = request.session.get("user_id")
    for field, old_value, new_value in rule_changes:
        db.add(LeagueChange(league_id=league.id, user_id=user_id, field=field, old_value=old_value,
                            new_value=new_value, affected_nights=published_nights))
    changes = admin_audit.diff(before, admin_audit.values(league))
    if changes:
        admin_audit.audit(db, request.user, admin_audit.UPDATE, league, changes)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        errors = {"name": "A league with this name or slug already exists."}
        return _form_response(request, db, league=league, values=values, errors=errors, status_code=400)

    _flash(request, f"League \"{league.name}\" updated.")
    return _redirect(LIST_URL)


@router.post("/{league_id:int}/archive")
@require_admin()
async def archive_league(
    request: Request,
    league_id: int,
    csrf_token: str = Form(""),
    db: Session = Depends(get_db),
):
    verify_csrf_token(request, csrf_token)
    league = _get_league_or_404(db, league_id)

    if is_default_league(league):
        _flash(request, "The default league cannot be archived; existing data falls back to it.", "error")
        return _redirect(LIST_URL)

    league.is_active = False
    admin_audit.audit(db, request.user, admin_audit.ARCHIVE, league, {"is_active": [True, False]})
    db.commit()
    _flash(request, f"League \"{league.name}\" archived. Its teams, events and results are kept.")
    return _redirect(LIST_URL)


@router.post("/{league_id:int}/restore")
@require_admin()
async def restore_league(
    request: Request,
    league_id: int,
    csrf_token: str = Form(""),
    db: Session = Depends(get_db),
):
    verify_csrf_token(request, csrf_token)
    league = _get_league_or_404(db, league_id)
    if not league.is_active:
        admin_audit.audit(db, request.user, admin_audit.RESTORE, league, {"is_active": [False, True]})
    league.is_active = True
    db.commit()
    _flash(request, f"League \"{league.name}\" restored.")
    return _redirect(LIST_URL)


@router.post("/{league_id:int}/delete")
@require_admin()
async def delete_league(
    request: Request,
    league_id: int,
    csrf_token: str = Form(""),
    db: Session = Depends(get_db),
):
    verify_csrf_token(request, csrf_token)
    league = _get_league_or_404(db, league_id)

    if is_default_league(league):
        _flash(request, "The default league cannot be deleted.", "error")
        return _redirect(LIST_URL)

    usage = league_usage(db, league.id)
    if any(usage.values()):
        parts = ", ".join(f"{count} {key.replace('_', ' ')}" for key, count in usage.items() if count)
        _flash(
            request,
            f"League \"{league.name}\" is still in use ({parts}) and cannot be deleted. Archive it instead.",
            "error",
        )
        return _redirect(LIST_URL)

    name = league.name
    admin_audit.audit(db, request.user, admin_audit.DELETE, league, admin_audit.deleted(league))
    # Share-image looks are settings, not usage: they go with the league.
    db.query(VenueBrand).filter(VenueBrand.league_id == league.id).delete(synchronize_session=False)
    db.query(LeagueChange).filter(LeagueChange.league_id == league.id).delete(synchronize_session=False)
    db.delete(league)
    db.commit()
    _flash(request, f"League \"{name}\" deleted.")
    return _redirect(LIST_URL)


# --- Seasons ------------------------------------------------------------------

SEASON_ERRORS = {
    "name": "Please give the season a name (at least 2 characters).",
    "dates": "Please enter a start and an end date.",
    "end_before_start": "The season cannot end before it starts.",
    "too_long": "A season can be at most three years long.",
    "halfway_outside": "The halfway date must lie within the season.",
}


def _parse_day(value: str):
    from datetime import date

    value = (value or "").strip()
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _apply_season_form(db: Session, request: Request, league: League, season: Optional[Season],
                       name: str, start_date: str, end_date: str, halfway: str) -> None:
    name = _clean(name)[:100]
    start, end, half = _parse_day(start_date), _parse_day(end_date), _parse_day(halfway)
    try:
        validate_season(name, start, end, half)
    except SeasonValidationError as exc:
        _flash(request, SEASON_ERRORS.get(str(exc), "Invalid season."), kind="error")
        return
    is_new = season is None
    if season is None:
        season = Season(league_id=league.id)
        db.add(season)
    before = {} if is_new else admin_audit.values(season)
    season.name = name
    season.start_date = start
    season.end_date = end
    season.halfway_date = half
    try:
        db.flush()
        changes = admin_audit.diff(before, admin_audit.values(season))
        changes.pop("id", None)
        if changes:
            admin_audit.audit(db, request.user, admin_audit.CREATE if is_new else admin_audit.UPDATE, season,
                              changes)
        db.commit()
    except IntegrityError:
        db.rollback()
        _flash(request, "This league already has a season with that name.", kind="error")
        return
    _flash(request, f"Season \"{name}\" saved (halfway standings until {halfway_date(season).strftime('%d.%m.%Y')}).")


@router.post("/{league_id:int}/seasons")
@require_admin()
async def create_season(
    request: Request,
    league_id: int,
    name: str = Form(""),
    start_date: str = Form(""),
    end_date: str = Form(""),
    halfway_date_value: str = Form("", alias="halfway_date"),
    csrf_token: str = Form(""),
    db: Session = Depends(get_db),
):
    verify_csrf_token(request, csrf_token)
    league = _get_league_or_404(db, league_id)
    _apply_season_form(db, request, league, None, name, start_date, end_date, halfway_date_value)
    return _redirect(f"/admin/leagues/{league.id}#seasons")


@router.post("/{league_id:int}/seasons/{season_id:int}")
@require_admin()
async def update_season(
    request: Request,
    league_id: int,
    season_id: int,
    name: str = Form(""),
    start_date: str = Form(""),
    end_date: str = Form(""),
    halfway_date_value: str = Form("", alias="halfway_date"),
    csrf_token: str = Form(""),
    db: Session = Depends(get_db),
):
    verify_csrf_token(request, csrf_token)
    league = _get_league_or_404(db, league_id)
    season = db.query(Season).filter(Season.id == season_id, Season.league_id == league.id).first()
    if season is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Season not found")
    _apply_season_form(db, request, league, season, name, start_date, end_date, halfway_date_value)
    return _redirect(f"/admin/leagues/{league.id}#seasons")


@router.post("/{league_id:int}/seasons/{season_id:int}/delete")
@require_admin()
async def delete_season(
    request: Request,
    league_id: int,
    season_id: int,
    csrf_token: str = Form(""),
    db: Session = Depends(get_db),
):
    """Delete a season. Only the date window goes; quiz nights and results stay."""
    verify_csrf_token(request, csrf_token)
    league = _get_league_or_404(db, league_id)
    season = db.query(Season).filter(Season.id == season_id, Season.league_id == league.id).first()
    if season is not None:
        admin_audit.audit(db, request.user, admin_audit.DELETE, season, admin_audit.deleted(season))
        db.delete(season)
        db.commit()
        _flash(request, f"Season \"{season.name}\" deleted. Results are kept.")
    return _redirect(f"/admin/leagues/{league.id}#seasons")
