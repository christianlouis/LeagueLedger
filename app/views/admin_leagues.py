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
import re
import secrets
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..auth.permissions import require_admin
from ..db import get_db
from ..league_context import DEFAULT_LEAGUE_SLUG, slugify
from ..models import Event, League, QRCode, QRSet, Team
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


def _form_response(
    request: Request,
    db: Session,
    *,
    league: Optional[League],
    values: Dict[str, str],
    errors: Optional[Dict[str, str]] = None,
    status_code: int = 200,
) -> HTMLResponse:
    return templates.TemplateResponse(
        "admin/leagues/form.html",
        {
            "request": request,
            "league": league,
            "is_new": league is None,
            "is_default": bool(league and is_default_league(league)),
            "usage": league_usage(db, league.id) if league else None,
            "values": values,
            "errors": errors or {},
            "csrf_token": get_csrf_token(request),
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
            "request": request,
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
    values = {"name": "", "slug": "", "description": "", "publisher_name": ""}
    return _form_response(request, db, league=None, values=values)


@router.post("/new")
@require_admin()
async def create_league(
    request: Request,
    name: str = Form(""),
    slug: str = Form(""),
    description: str = Form(""),
    publisher_name: str = Form(""),
    csrf_token: str = Form(""),
    db: Session = Depends(get_db),
):
    verify_csrf_token(request, csrf_token)

    name = _clean(name)
    slug = _clean(slug).lower() or slugify(name)
    description = _clean(description)
    publisher_name = _clean(publisher_name)
    values = {"name": name, "slug": slug, "description": description, "publisher_name": publisher_name}

    errors = validate_league_form(db, name, slug, description, publisher_name)
    if errors:
        return _form_response(request, db, league=None, values=values, errors=errors, status_code=400)

    league = League(
        name=name,
        slug=slug,
        description=description or None,
        publisher_name=publisher_name or None,
        is_active=True,
    )
    db.add(league)
    try:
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
    csrf_token: str = Form(""),
    db: Session = Depends(get_db),
):
    verify_csrf_token(request, csrf_token)
    league = _get_league_or_404(db, league_id)

    name = _clean(name)
    slug = _clean(slug).lower() or slugify(name)
    description = _clean(description)
    publisher_name = _clean(publisher_name)
    values = {"name": name, "slug": slug, "description": description, "publisher_name": publisher_name}

    errors = validate_league_form(db, name, slug, description, publisher_name, league=league)
    if errors:
        return _form_response(request, db, league=league, values=values, errors=errors, status_code=400)

    league.name = name
    league.slug = slug
    league.description = description or None
    league.publisher_name = publisher_name or None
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
    db.delete(league)
    db.commit()
    _flash(request, f"League \"{name}\" deleted.")
    return _redirect(LIST_URL)
