"""Consent and "connected apps" pages of the MCP server (#178, #281).

``/mcp/consent`` is where the OAuth ``/oauth/authorize`` endpoint sends the
browser: the user signs in with their normal LeagueLedger login, sees which app
asks for which permission and allows or denies it. ``/mcp/connections`` lists
the user's connected apps and disconnects them.

Both are ordinary cookie-session pages, so the global Origin check
(app/csrf.py) protects their POST forms.
"""
from __future__ import annotations

from typing import Optional
from urllib.parse import quote, urlsplit

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from ..db import SessionLocal
from ..mcp_server.oauth import SCOPE_READ, SCOPE_WRITE, revoke_user_grant, scope_string, user_grants
from ..models import McpOAuthClient, User
from ..quiz_results import quizmaster_scopes
from ..security_headers import FORM_ACTION_STATE_KEY, form_action_source
from ..templates_config import templates

router = APIRouter()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _provider(request: Request):
    mcp = getattr(request.app.state, "mcp", None)
    return mcp.provider if mcp is not None else None


def _user(request: Request, db: Session) -> Optional[User]:
    user_id = request.session.get("user_id")
    if not user_id:
        return None
    user = db.get(User, user_id)
    return user if user is not None and user.is_active is not False else None


def _login_redirect(request: Request) -> RedirectResponse:
    target = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    return RedirectResponse(f"/auth/login?next={quote(target, safe='')}", status_code=303)


def _error(request: Request, message: str, status_code: int = 400):
    return templates.TemplateResponse("error.html", {"request": request, "error": message},
                                      status_code=status_code)


def _pending(request: Request, db: Session, req: str):
    """(provider, request dict, client row) or None when anything does not fit."""
    provider = _provider(request)
    if provider is None:
        return None
    pending = provider.load_consent_request(req or "")
    if pending is None:
        return None
    client = db.query(McpOAuthClient).filter(McpOAuthClient.client_id == pending["c"]).first()
    if client is None or pending["r"] not in [str(u) for u in client.client_metadata.get("redirect_uris", [])]:
        return None
    return provider, pending, client


@router.get("/consent", response_class=HTMLResponse)
async def consent_page(request: Request, req: str = "", db: Session = Depends(get_db)):
    found = _pending(request, db, req)
    if found is None:
        return _error(request, "This connection request is invalid or has expired. Start connecting again in your app.")
    user = _user(request, db)
    if user is None:
        return _login_redirect(request)
    _, pending, client = found
    # The form's POST answers with a redirect to the app: allow it in the CSP.
    source = form_action_source(pending["r"])
    if source:
        setattr(request.state, FORM_ACTION_STATE_KEY, [source])
    managed = [scope.league.name for scope in quizmaster_scopes(db, user)]
    return templates.TemplateResponse("mcp/consent.html", {
        "request": request,
        "req": req,
        "client_name": client.client_name or client.client_id,
        "redirect_host": urlsplit(pending["r"]).netloc or pending["r"],
        "asks_write": SCOPE_WRITE in pending["sc"].split(),
        "managed_leagues": managed,
        "user": user,
    })


@router.post("/consent")
async def consent_submit(request: Request, req: str = Form(""), decision: str = Form(""),
                         allow_write: Optional[str] = Form(None), db: Session = Depends(get_db)):
    found = _pending(request, db, req)
    if found is None:
        return _error(request, "This connection request is invalid or has expired. Start connecting again in your app.")
    user = _user(request, db)
    if user is None:
        return _login_redirect(request)
    provider, pending, _ = found
    if decision != "allow":
        return RedirectResponse(provider.deny_url(pending), status_code=303)
    asked = pending["sc"].split()
    granted = [SCOPE_READ] + ([SCOPE_WRITE] if SCOPE_WRITE in asked and allow_write else [])
    pending = {**pending, "sc": scope_string(granted)}
    url = provider.approve(db, user, pending)
    db.commit()
    return RedirectResponse(url, status_code=303)


@router.get("/connections", response_class=HTMLResponse)
async def connections_page(request: Request, db: Session = Depends(get_db)):
    user = _user(request, db)
    if user is None:
        return _login_redirect(request)
    return templates.TemplateResponse("mcp/connections.html", {
        "request": request,
        "connections": user_grants(db, user.id),
        "removed": request.query_params.get("removed") == "1",
    })


@router.post("/connections/{grant_id}/revoke")
async def revoke_connection(request: Request, grant_id: int, db: Session = Depends(get_db)):
    user = _user(request, db)
    if user is None:
        return _login_redirect(request)
    if revoke_user_grant(db, user.id, grant_id):
        db.commit()
    return RedirectResponse("/mcp/connections?removed=1", status_code=303)
