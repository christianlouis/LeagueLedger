"""Wallet passes (#180): opt-in page, downloads, QR target and Apple's web service.

* ``/wallet`` (logged in): create a player or team pass after ticking the
  consent box, add it to Apple/Google Wallet, revoke it.
* ``/w/<serial>``: where the QR code points. A team pass opens the public team
  page; a player pass shows the player's public card (only while the player is
  listed in the player table, else the team page). Revoked: 404.
* ``/wallet/apple/v1/...``: Apple's PassKit web service (device registration,
  changed serials, latest pass, log), authenticated per pass with
  ``Authorization: ApplePass <authenticationToken>``.

Without credentials (``app.wallet.config``) every route answers 404.
"""
from __future__ import annotations

import hmac
import logging
from datetime import datetime, timezone
from email.utils import format_datetime, parsedate_to_datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Team, TeamMembership, User, WalletPass, WalletPassRegistration
from ..players import _player_hidden
from ..templates_config import templates
from ..wallet import config, service

logger = logging.getLogger(__name__)

router = APIRouter()
public_router = APIRouter()
apple_router = APIRouter()

NO_STORE = {"Cache-Control": "no-store"}


def _require_wallet() -> None:
    if not config.wallet_enabled():
        raise HTTPException(status_code=404)


def _current_user(request: Request, db: Session) -> Optional[User]:
    user_id = request.session.get("user_id")
    user = db.get(User, user_id) if user_id else None
    return user if user is not None and user.is_active is not False else None


def _own_pass(db: Session, user: User, serial: str) -> WalletPass:
    wallet_pass = service.find_pass(db, serial)
    if wallet_pass is None or wallet_pass.user_id != user.id or not service.is_valid(db, wallet_pass):
        raise HTTPException(status_code=404)
    return wallet_pass


# --------------------------------------------------------------------------- #
# Opt-in page
# --------------------------------------------------------------------------- #

@router.get("")
@router.get("/")
def wallet_page(request: Request, db: Session = Depends(get_db)):
    _require_wallet()
    user = _current_user(request, db)
    if user is None:
        return RedirectResponse("/auth/login?next=/wallet", status_code=303)
    teams = (
        db.query(Team).join(TeamMembership, TeamMembership.team_id == Team.id)
        .filter(TeamMembership.user_id == user.id, Team.is_active.isnot(False))
        .order_by(Team.name).all()
    )
    passes = service.user_passes(db, user)
    by_key = {(p.team_id, p.kind): p for p in passes}
    previews = {p.id: service.pass_content(db, p) for p in passes}
    try:
        selected_team = int(request.query_params.get("team_id") or 0)
    except ValueError:
        selected_team = 0
    return templates.TemplateResponse(
        "wallet/index.html",
        {
            "request": request,
            "user": user,
            "teams": teams,
            "passes": passes,
            "by_key": by_key,
            "previews": previews,
            "selected_team": selected_team,
            "listed": not _player_hidden(user),
            "apple": config.apple_enabled(),
            "google": config.google_enabled(),
            "message": request.query_params.get("message"),
            "error": request.query_params.get("error"),
        },
        headers=NO_STORE,
    )


@router.post("/passes")
async def create_pass(request: Request, db: Session = Depends(get_db)):
    _require_wallet()
    user = _current_user(request, db)
    if user is None:
        return RedirectResponse("/auth/login?next=/wallet", status_code=303)
    form = await request.form()
    kind = str(form.get("kind") or "")
    try:
        team = db.get(Team, int(form.get("team_id") or 0))
    except ValueError:
        team = None
    if kind not in service.KINDS or team is None:
        raise HTTPException(status_code=400)
    if form.get("consent") != "1":
        return RedirectResponse(f"/wallet?team_id={team.id}&error=consent", status_code=303)
    try:
        wallet_pass = service.get_or_create_pass(db, user, team, kind)
    except PermissionError:
        raise HTTPException(status_code=403) from None
    db.commit()
    return RedirectResponse(f"/wallet?message=created#pass-{wallet_pass.id}", status_code=303)


@router.get("/passes/{serial}/apple")
def download_apple(serial: str, request: Request, db: Session = Depends(get_db)):
    apple = config.apple_config()
    if apple is None:
        raise HTTPException(status_code=404)
    user = _current_user(request, db)
    if user is None:
        return RedirectResponse("/auth/login?next=/wallet", status_code=303)
    wallet_pass = _own_pass(db, user, serial)
    return _pkpass_response(db, apple, wallet_pass)


@router.get("/passes/{serial}/google")
def save_google(serial: str, request: Request, db: Session = Depends(get_db)):
    google = config.google_config()
    if google is None:
        raise HTTPException(status_code=404)
    user = _current_user(request, db)
    if user is None:
        return RedirectResponse("/auth/login?next=/wallet", status_code=303)
    wallet_pass = _own_pass(db, user, serial)
    from ..wallet.google import save_url

    return RedirectResponse(save_url(google, wallet_pass.serial, service.pass_content(db, wallet_pass)),
                            status_code=303, headers={**NO_STORE, "Referrer-Policy": "no-referrer"})


@router.post("/passes/{serial}/revoke")
def revoke_pass(serial: str, request: Request, db: Session = Depends(get_db)):
    _require_wallet()
    user = _current_user(request, db)
    if user is None:
        return RedirectResponse("/auth/login?next=/wallet", status_code=303)
    wallet_pass = service.find_pass(db, serial)
    if wallet_pass is None or wallet_pass.user_id != user.id:
        raise HTTPException(status_code=404)
    service.revoke(db, wallet_pass)
    wallet_pass.content_hash = service.content_hash(service.pass_content(db, wallet_pass))
    db.commit()
    service.notify_in_background([wallet_pass.id])
    return RedirectResponse("/wallet?message=revoked", status_code=303)


@router.get("/logo.png")
def google_logo():
    if not config.google_enabled():
        raise HTTPException(status_code=404)
    from ..wallet.images import google_logo_png

    return Response(google_logo_png(), media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})


# --------------------------------------------------------------------------- #
# QR target
# --------------------------------------------------------------------------- #

@public_router.get("/w/{serial}")
def pass_landing(serial: str, request: Request, db: Session = Depends(get_db)):
    _require_wallet()
    wallet_pass = service.find_pass(db, serial)
    if not service.is_valid(db, wallet_pass):
        raise HTTPException(status_code=404)
    headers = {"Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex", **NO_STORE}
    team = wallet_pass.team
    owner = wallet_pass.user
    if wallet_pass.kind == service.KIND_TEAM or _player_hidden(owner):
        return RedirectResponse(f"/teams/{team.id}", status_code=303, headers=headers)
    content = service.pass_content(db, wallet_pass)
    return templates.TemplateResponse(
        "wallet/public_pass.html",
        {"request": request, "content": content, "team": team, "league": team.league,
         "user": _current_user(request, db)},
        headers=headers,
    )


# --------------------------------------------------------------------------- #
# Apple PassKit web service
# --------------------------------------------------------------------------- #

def _apple_or_404():
    apple = config.apple_config()
    if apple is None:
        raise HTTPException(status_code=404)
    return apple


def _authorized_pass(request: Request, db: Session, pass_type_id: str, serial: str) -> WalletPass:
    apple = _apple_or_404()
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    wallet_pass = service.find_pass(db, serial) if pass_type_id == apple.pass_type_id else None
    if (
        wallet_pass is None
        or scheme != "ApplePass"
        or not token
        or not hmac.compare_digest(token.strip().encode(), wallet_pass.auth_token.encode())
    ):
        raise HTTPException(status_code=401)
    return wallet_pass


def _epoch(value: datetime) -> int:
    return int(value.replace(tzinfo=timezone.utc).timestamp())


def _pkpass_response(db: Session, apple, wallet_pass: WalletPass) -> Response:
    from ..wallet.apple import build_pkpass

    if service.refresh(db, wallet_pass):
        db.commit()
    body = build_pkpass(apple, wallet_pass.serial, wallet_pass.auth_token, service.pass_content(db, wallet_pass))
    return Response(body, media_type="application/vnd.apple.pkpass", headers={
        **NO_STORE,
        "Content-Disposition": 'attachment; filename="leagueledger.pkpass"',
        "Last-Modified": format_datetime(wallet_pass.updated_at.replace(tzinfo=timezone.utc), usegmt=True),
    })


@apple_router.post("/v1/devices/{device_id}/registrations/{pass_type_id}/{serial}")
async def apple_register(device_id: str, pass_type_id: str, serial: str, request: Request,
                         db: Session = Depends(get_db)):
    wallet_pass = _authorized_pass(request, db, pass_type_id, serial)
    try:
        payload = await request.json()
    except ValueError:
        payload = {}
    push_token = str((payload or {}).get("pushToken") or "").strip() if isinstance(payload, dict) else ""
    if not push_token or len(push_token) > 255 or not device_id or len(device_id) > 128:
        return Response(status_code=400)
    existing = db.query(WalletPassRegistration).filter(
        WalletPassRegistration.pass_id == wallet_pass.id, WalletPassRegistration.device_library_id == device_id
    ).first()
    if existing is not None:
        existing.push_token = push_token
        db.commit()
        return Response(status_code=200)
    db.add(WalletPassRegistration(pass_id=wallet_pass.id, device_library_id=device_id, push_token=push_token))
    try:
        db.commit()
    except IntegrityError:  # the same device registered on another replica meanwhile
        db.rollback()
        return Response(status_code=200)
    return Response(status_code=201)


@apple_router.delete("/v1/devices/{device_id}/registrations/{pass_type_id}/{serial}")
def apple_unregister(device_id: str, pass_type_id: str, serial: str, request: Request,
                     db: Session = Depends(get_db)):
    wallet_pass = _authorized_pass(request, db, pass_type_id, serial)
    db.query(WalletPassRegistration).filter(
        WalletPassRegistration.pass_id == wallet_pass.id, WalletPassRegistration.device_library_id == device_id
    ).delete(synchronize_session=False)
    db.commit()
    return Response(status_code=200)


@apple_router.get("/v1/devices/{device_id}/registrations/{pass_type_id}")
def apple_serials(device_id: str, pass_type_id: str, request: Request, db: Session = Depends(get_db)):
    apple = _apple_or_404()
    if pass_type_id != apple.pass_type_id:
        return Response(status_code=204)
    passes = (
        db.query(WalletPass).join(WalletPassRegistration, WalletPassRegistration.pass_id == WalletPass.id)
        .filter(WalletPassRegistration.device_library_id == device_id).all()
    )
    if not passes:
        return Response(status_code=204)
    changed = [wallet_pass for wallet_pass in passes if service.refresh(db, wallet_pass)]
    if changed:
        db.commit()
    try:
        since = int(request.query_params.get("passesUpdatedSince") or 0)
    except ValueError:
        since = 0
    updated = [wallet_pass for wallet_pass in passes if _epoch(wallet_pass.updated_at) > since]
    if not updated:
        return Response(status_code=204)
    return JSONResponse({
        "serialNumbers": sorted(wallet_pass.serial for wallet_pass in updated),
        "lastUpdated": str(max(_epoch(wallet_pass.updated_at) for wallet_pass in passes)),
    })


@apple_router.get("/v1/passes/{pass_type_id}/{serial}")
def apple_latest_pass(pass_type_id: str, serial: str, request: Request, db: Session = Depends(get_db)):
    apple = _apple_or_404()
    wallet_pass = _authorized_pass(request, db, pass_type_id, serial)
    if service.refresh(db, wallet_pass):
        db.commit()
    since = request.headers.get("if-modified-since")
    if since:
        try:
            if _epoch(wallet_pass.updated_at) <= int(parsedate_to_datetime(since).timestamp()):
                return Response(status_code=304)
        except (TypeError, ValueError):
            pass
    return _pkpass_response(db, apple, wallet_pass)


@apple_router.post("/v1/log")
async def apple_log(request: Request):
    _apple_or_404()
    try:
        payload = await request.json()
    except ValueError:
        payload = {}
    logs = payload.get("logs") if isinstance(payload, dict) else None
    for line in (logs or [])[:20]:
        logger.info("Apple Wallet device log: %s", str(line)[:300])
    return Response(status_code=200)
