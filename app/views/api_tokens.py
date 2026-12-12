#!/usr/bin/env python3
"""Personal API tokens on the settings page (#177, #178).

* ``GET  /settings/api-tokens`` - the user's tokens (name, prefix, scopes,
  league, created, last used, state) and the form for a new one.
* ``POST /settings/api-tokens`` - create a token; the plain token is shown on
  the response page once and never again (only its hash is stored).
* ``POST /settings/api-tokens/{id}/revoke`` - revoke one of the user's own tokens.

Cookie-session pages: every POST needs the form CSRF token (and passes the
origin check of app/csrf.py).
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from ..api_tokens import SCOPE_CHOICES, ApiTokenError, create_token, revoke_token, token_state, user_tokens
from ..db import SessionLocal
from ..models import League
from ..templates_config import templates
from .quizmaster import csrf_token, csrf_valid, current_user, login_redirect

router = APIRouter()

ERRORS = {
    "csrf": "Your session has expired. Please try again.",
    "missing_name": "Please give the token a name.",
    "invalid_scope": "Please choose what the token may do.",
    "invalid_league": "Please choose a league from the list.",
    "invalid_expiry": "Please choose a validity from the list.",
    "too_many_tokens": "You have reached the maximum number of active tokens. Revoke one first.",
}
EXPIRY_CHOICES = (30, 90, 365)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _leagues(db: Session):
    return (db.query(League).filter(League.is_active == True, League.pub_group_id.is_(None))  # noqa: E712
            .order_by(League.name).all())


def _page(request: Request, db: Session, user, new_token: Optional[str] = None, error: Optional[str] = None,
          status_code: int = 200):
    tokens = user_tokens(db, user)
    response = templates.TemplateResponse("settings/api_tokens.html", {
        "request": request,
        "user": user,
        "tokens": tokens,
        "states": {token.id: token_state(token) for token in tokens},
        "leagues": _leagues(db),
        "expiry_choices": EXPIRY_CHOICES,
        "csrf_token": csrf_token(request),
        "new_token": new_token,
        "error": ERRORS.get(error, error) if error else None,
        "saved": request.query_params.get("revoked") == "1",
    }, status_code=status_code)
    # The page may show a fresh token: keep it out of every cache.
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("", response_class=HTMLResponse)
async def api_tokens_page(request: Request, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return login_redirect(request)
    return _page(request, db, user)


@router.post("", response_class=HTMLResponse)
async def api_tokens_create(request: Request, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return login_redirect(request)
    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")):
        return _page(request, db, user, error="csrf", status_code=403)
    scope = form.get("scope") or "read"
    try:
        league_id = int(form.get("league_id") or 0) or None
        expires = int(form.get("expires_in_days") or 0) or None
    except ValueError:
        return _page(request, db, user, error="invalid_league", status_code=400)
    if expires is not None and expires not in EXPIRY_CHOICES:
        return _page(request, db, user, error="invalid_expiry", status_code=400)
    if scope not in SCOPE_CHOICES:
        return _page(request, db, user, error="invalid_scope", status_code=400)
    if league_id is not None and league_id not in {league.id for league in _leagues(db)}:
        return _page(request, db, user, error="invalid_league", status_code=400)
    try:
        _token, value = create_token(db, user, form.get("name") or "", scope=scope, league_id=league_id,
                                     expires_in_days=expires)
    except ApiTokenError as exc:
        db.rollback()
        return _page(request, db, user, error=str(exc), status_code=400)
    db.commit()
    return _page(request, db, user, new_token=value, status_code=201)


@router.post("/{token_id}/revoke")
async def api_tokens_revoke(request: Request, token_id: int, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return login_redirect(request)
    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")):
        return _page(request, db, user, error="csrf", status_code=403)
    if not revoke_token(db, user, token_id):
        db.rollback()
        return _page(request, db, user, status_code=404)
    db.commit()
    return RedirectResponse("/settings/api-tokens?revoked=1", status_code=303)
