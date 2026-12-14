"""Native app endpoints (app/mobile.py has the rules).

    GET  /mobile/pubs                       pubs for the home-pub picker (JSON, public)
    GET  /mobile/login?challenge=&provider= system browser: start the sign-in
    GET  /mobile/login/done?challenge=      system browser: "open the app as <name>?"
    POST /mobile/login/done                 system browser: code -> leagueledger://auth
    GET  /mobile/login/exchange             app web view: code + verifier (+ next) -> session
    GET  /mobile/push                       is this phone registered? (web view)
    POST /mobile/push                       register the phone's Expo token (web view)
    POST /mobile/push/remove                forget it (web view)
    GET  /.well-known/apple-app-site-association, /.well-known/assetlinks.json
"""
from __future__ import annotations

import json
from typing import Optional
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from .. import mobile, tenant
from ..db import get_db
from ..models import Pub, User
from ..security_config import safe_next_url
from ..templates_config import templates
from ..utils.rate_limit import RateLimiter, client_key
from .quizmaster import csrf_token, csrf_valid

router = APIRouter()
well_known_router = APIRouter()

NO_STORE = {"Cache-Control": "no-store"}
MAX_BODY = 2048
code_limiter = RateLimiter(max_requests=30, window_seconds=300)
LOGIN_NEXT_KEY = "login_next"  # same key as app.views.auth.LOGIN_NEXT_KEY


def _user(request: Request, db: Session) -> Optional[User]:
    user_id = request.session.get("user_id")
    if not user_id:
        return None
    user = db.get(User, user_id)
    return user if user is not None and user.is_active is not False else None


async def _json(request: Request):
    body = await request.body()
    if len(body) > MAX_BODY:
        return None
    try:
        return json.loads(body or b"{}")
    except ValueError:
        return None


# --------------------------------------------------------------------------- #
# Home pub picker
# --------------------------------------------------------------------------- #

@router.get("/pubs", include_in_schema=False)
def pubs(db: Session = Depends(get_db)):
    """Active pubs for the first start of the app. Demo pubs (sales showcase) are left out."""
    rows = (db.query(Pub).filter(Pub.is_active == True, Pub.is_demo.isnot(True))  # noqa: E712
            .order_by(Pub.name).all())
    items = []
    for pub in rows:
        theme = tenant.directory.by_slug(pub.slug)
        items.append({
            "slug": pub.slug,
            "name": pub.name,
            "appName": theme.app_name if theme else pub.name,
            "city": pub.city or "",
            "themeColor": theme.theme_color if theme else tenant.DEFAULT_PRIMARY,
            "backgroundColor": theme.background_color if theme else tenant.DEFAULT_PAPER,
            "icon": theme.icon_url(192) if theme else None,
            "home": f"/?pub={quote(pub.slug)}",
        })
    return JSONResponse({"pubs": items}, headers={"Cache-Control": "public, max-age=300"})


# --------------------------------------------------------------------------- #
# Login hand-over
# --------------------------------------------------------------------------- #

def _done_url(challenge: str) -> str:
    return "/mobile/login/done?" + urlencode({"challenge": challenge})


@router.get("/login", include_in_schema=False)
def login_start(request: Request, challenge: Optional[str] = None, provider: Optional[str] = None):
    """Opened by the app in the system browser (ASWebAuthenticationSession / Custom Tab)."""
    if not mobile.valid_challenge(challenge):
        return JSONResponse({"error": "bad challenge"}, status_code=400, headers=NO_STORE)
    target = _done_url(challenge)
    if provider:
        from ..auth.oauth import oauth_manager

        known = {p["id"] for p in oauth_manager.get_available_providers()}
        if provider not in known:
            return JSONResponse({"error": "unknown provider"}, status_code=400, headers=NO_STORE)
        request.session[LOGIN_NEXT_KEY] = target
        return RedirectResponse(f"/auth/oauth-login/{quote(provider)}", status_code=303)
    return RedirectResponse("/auth/login?" + urlencode({"next": target}), status_code=303)


@router.get("/login/done", response_class=HTMLResponse, include_in_schema=False)
def login_done(request: Request, challenge: Optional[str] = None, db: Session = Depends(get_db)):
    """After the sign-in: one tap to hand the account to the app.

    The tap (a same-origin POST) is what stops a foreign page from silently
    sending a signed-in browser's account to whatever app claims the URL scheme.
    """
    if not mobile.valid_challenge(challenge):
        return RedirectResponse("/", status_code=303)
    user = _user(request, db)
    if user is None:
        return RedirectResponse("/auth/login?" + urlencode({"next": _done_url(challenge)}), status_code=303)
    return templates.TemplateResponse("mobile/login_done.html", {
        "request": request, "user": user, "challenge": challenge, "csrf_token": csrf_token(request),
    }, headers=NO_STORE)


@router.post("/login/done", include_in_schema=False)
async def login_done_post(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    challenge = form.get("challenge")
    user = _user(request, db)
    if user is None or not mobile.valid_challenge(challenge) or not csrf_valid(request, form.get("csrf_token")):
        return RedirectResponse("/", status_code=303)
    if not code_limiter.allow(client_key(request)):
        return Response("Too many attempts", status_code=429, headers=NO_STORE)
    code = mobile.issue_code(db, user, challenge)
    # The system browser's own session is not needed any more.
    request.session.clear()
    return RedirectResponse(f"{mobile.APP_CALLBACK}?" + urlencode({"code": code}), status_code=303,
                            headers=NO_STORE)


@router.get("/login/exchange", include_in_schema=False)
def login_exchange(request: Request, code: Optional[str] = None, verifier: Optional[str] = None,
                   next: Optional[str] = None, db: Session = Depends(get_db)):
    """Loaded by the app's web view; sets the session there, then goes on to ``next``."""
    if request.headers.get(mobile.APP_HEADER) != "1" or not code_limiter.allow(client_key(request)):
        return RedirectResponse("/auth/login", status_code=303)
    user = mobile.redeem_code(db, code, verifier)
    if user is None:
        return RedirectResponse("/auth/login?error=Login+expired.+Please+try+again.", status_code=303)
    from ..i18n import request_language
    from ..language import start_session_language
    from .auth import _home_after_login

    ui_language = request_language(request)
    home_pub = request.session.get(tenant.SESSION_KEY)
    request.session.clear()
    if home_pub:
        request.session[tenant.SESSION_KEY] = home_pub
    start_session_language(request, user, ui_language)
    user.last_login = mobile._utcnow()
    db.commit()
    request.session["user_id"] = user.id
    request.session["username"] = user.username
    request.session["is_authenticated"] = True
    request.session["is_admin"] = user.is_admin
    target = safe_next_url(next, "") if next and not next.startswith("/mobile/") else ""
    return RedirectResponse(target or _home_after_login(db, user), status_code=303, headers=NO_STORE)


# --------------------------------------------------------------------------- #
# Push registration (called from pwa.js inside the app's web view)
# --------------------------------------------------------------------------- #

@router.get("/push", include_in_schema=False)
def push_state(request: Request, token: Optional[str] = None, db: Session = Depends(get_db)):
    user = _user(request, db)
    return JSONResponse({
        "enabled": mobile.push_enabled(),
        "signedIn": user is not None,
        "subscribed": bool(user and token and mobile.has_device(db, user.id, token)),
    }, headers=NO_STORE)


@router.post("/push", include_in_schema=False)
async def push_register(request: Request, db: Session = Depends(get_db)):
    user = _user(request, db)
    if user is None:
        return JSONResponse({"error": "login required"}, status_code=401, headers=NO_STORE)
    if not mobile.push_enabled():
        return JSONResponse({"error": "push disabled"}, status_code=503, headers=NO_STORE)
    try:
        mobile.save_device(db, user, await _json(request))
    except mobile.InvalidDevice as exc:
        return JSONResponse({"error": str(exc)}, status_code=400, headers=NO_STORE)
    return JSONResponse({"ok": True}, headers=NO_STORE)


@router.post("/push/remove", include_in_schema=False)
async def push_remove(request: Request, db: Session = Depends(get_db)):
    user = _user(request, db)
    if user is None:
        return JSONResponse({"error": "login required"}, status_code=401, headers=NO_STORE)
    data = await _json(request) or {}
    token = data.get("token") if isinstance(data, dict) else None
    removed = mobile.remove_devices(db, user, token if isinstance(token, str) else None)
    return JSONResponse({"ok": True, "removed": removed}, headers=NO_STORE)


# --------------------------------------------------------------------------- #
# App links
# --------------------------------------------------------------------------- #

@well_known_router.get("/.well-known/apple-app-site-association", include_in_schema=False)
def apple_app_site_association():
    data = mobile.apple_app_site_association()
    if data is None:
        return Response(status_code=404)
    return JSONResponse(data, headers={"Cache-Control": "public, max-age=3600"})


@well_known_router.get("/.well-known/assetlinks.json", include_in_schema=False)
def assetlinks():
    data = mobile.asset_links()
    if data is None:
        return Response(status_code=404)
    return JSONResponse(data, headers={"Cache-Control": "public, max-age=3600"})
