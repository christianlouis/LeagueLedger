#!/usr/bin/env python3
"""API keys for quizmasters, publicans and admins (#177).

* ``GET  /quizmaster/api-keys`` - keys of a league and the form for a new one.
* ``POST /quizmaster/api-keys`` - create a key; the page shows it once.
* ``POST /quizmaster/api-keys/{key_id}/revoke`` - revoke a key.

Everyone with a quizmaster scope in a league may create keys for it; each key
acts with its creator's current rights (``app.api_keys``). People see and
revoke their own keys; admins see and revoke every key of the league.
"""
from typing import Optional
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from .. import admin_audit, api_keys
from ..calendar_feed import public_base_url
from ..db import SessionLocal
from ..models import ApiKey, League
from ..quiz_results import quizmaster_scopes
from ..templates_config import templates
from .api_v1 import DOCS_URL
from .quizmaster import csrf_token, csrf_valid, current_user, login_redirect

router = APIRouter()

EXPIRY_CHOICES = (0, 30, 90, 365)
ERRORS = {
    "csrf": "Your form expired. Please try again.",
    "not_allowed": "You may not create API keys for this league.",
    "missing_name": "Please give the key a name, e.g. the website or tool that uses it.",
    "too_many": "You already have %(max)s active keys for this league. Revoke one first.",
    "invalid_expiry": "Please choose a valid expiry.",
}
SCOPE_LABELS = {
    api_keys.SCOPE_READ: "Read league data (always included)",
    api_keys.SCOPE_NIGHTS_WRITE: "Plan quiz nights",
    api_keys.SCOPE_CARDS_WRITE: "Create winner cards",
}


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _parse_int(value) -> Optional[int]:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _page(request: Request, db: Session, user, scopes, league_id: Optional[int], *, created=None,
          error: Optional[str] = None, values: Optional[dict] = None, status_code: int = 200):
    scope = next((s for s in scopes if s.league.id == league_id), scopes[0])
    league = scope.league
    query = db.query(ApiKey).filter(ApiKey.league_id == league.id)
    if not user.is_admin:
        query = query.filter(ApiKey.user_id == user.id)
    keys = query.order_by(ApiKey.revoked_at.isnot(None), ApiKey.created_at.desc()).all()
    now = api_keys.utcnow()
    return templates.TemplateResponse(
        "quizmaster/api_keys.html",
        {
            "request": request,
            "user": user,
            "scopes": scopes,
            "league": league,
            "keys": keys,
            "now": now,
            "created": created,
            "error": error,
            "error_params": {"max": api_keys.MAX_ACTIVE_KEYS_PER_USER_AND_LEAGUE},
            "values": values or {"name": "", "scopes": [api_keys.SCOPE_READ], "expires": 0},
            "scope_labels": SCOPE_LABELS,
            "expiry_choices": EXPIRY_CHOICES,
            "csrf_token": csrf_token(request),
            "api_base": f"{public_base_url(request)}/api/v1",
            "docs_url": DOCS_URL,
        },
        status_code=status_code,
    )


@router.get("", response_class=HTMLResponse)
@router.get("/", response_class=HTMLResponse, include_in_schema=False)
async def api_keys_page(request: Request, league_id: Optional[int] = None, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return login_redirect(request)
    scopes = quizmaster_scopes(db, user)
    if not scopes:
        return RedirectResponse(url="/quizmaster/", status_code=303)
    return _page(request, db, user, scopes, league_id)


@router.post("", response_class=HTMLResponse)
@router.post("/", response_class=HTMLResponse, include_in_schema=False)
async def create_api_key(request: Request, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return login_redirect(request)
    scopes = quizmaster_scopes(db, user)
    if not scopes:
        return RedirectResponse(url="/quizmaster/", status_code=303)
    form = await request.form()
    league_id = _parse_int(form.get("league_id"))
    values = {
        "name": " ".join((form.get("name") or "").split())[:api_keys.NAME_MAX],
        "scopes": api_keys.clean_scopes(form.getlist("scopes")),
        "expires": _parse_int(form.get("expires")) or 0,
    }

    def fail(code: str, status_code: int = 400):
        return _page(request, db, user, scopes, league_id, error=ERRORS[code], values=values,
                     status_code=status_code)

    if not csrf_valid(request, form.get("csrf_token")):
        return fail("csrf", 403)
    league = db.get(League, league_id) if league_id else None
    if league is None or not api_keys.can_manage_keys(db, user, league.id):
        return fail("not_allowed", 403)
    if values["expires"] not in EXPIRY_CHOICES:
        return fail("invalid_expiry")
    try:
        created = api_keys.create_key(db, user, league, values["name"], values["scopes"],
                                      expires_in_days=values["expires"] or None)
    except api_keys.ApiKeyError as exc:
        db.rollback()
        return fail(str(exc), 403 if str(exc) == "not_allowed" else 400)
    admin_audit.audit(db, user, admin_audit.CREATE, created.row, admin_audit.created(created.row))
    db.commit()
    response = _page(request, db, user, scopes, league.id, created=created)
    response.headers["Cache-Control"] = "no-store"  # the page shows the key once
    return response


@router.post("/{key_id}/revoke")
async def revoke_api_key(request: Request, key_id: int, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return login_redirect(request)
    form = await request.form()
    key = db.get(ApiKey, key_id)
    if key is None or not api_keys.can_revoke(db, user, key):
        return RedirectResponse(url="/quizmaster/api-keys", status_code=303)
    if not csrf_valid(request, form.get("csrf_token")):
        return RedirectResponse(url=f"/quizmaster/api-keys?{urlencode({'league_id': key.league_id})}",
                                status_code=303)
    if key.revoked_at is None:
        api_keys.revoke_key(key)
        admin_audit.audit(db, user, admin_audit.UPDATE, key, {"revoked_at": [None, key.revoked_at]})
        db.commit()
    return RedirectResponse(url=f"/quizmaster/api-keys?{urlencode({'league_id': key.league_id})}",
                            status_code=303)
