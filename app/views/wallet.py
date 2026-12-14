"""Wallet passes (#180): add/remove buttons for players and the Apple PassKit web service.

Player routes (session, CSRF token from the team page form):
    POST /wallet/teams/{team_id}/apple      create the pass, redirect to the .pkpass
    GET  /wallet/passes/{serial}.pkpass     the signed pass (owner only)
    POST /wallet/teams/{team_id}/google     create the pass, redirect to Google's save page
    POST /wallet/passes/{serial}/remove     void the pass (phones get the void on the next refresh)

PassKit web service (called by iPhones, ``Authorization: ApplePass <token>``):
    POST/DELETE /wallet/apple/v1/devices/{device}/registrations/{pass_type}/{serial}
    GET  /wallet/apple/v1/devices/{device}/registrations/{pass_type}?passesUpdatedSince=
    GET  /wallet/apple/v1/passes/{pass_type}/{serial}
    POST /wallet/apple/v1/log
"""
from __future__ import annotations

import hmac
import logging
import time
from datetime import datetime, timezone
from email.utils import format_datetime, parsedate_to_datetime
from typing import Optional

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from .. import wallet, wallet_apple, wallet_google
from ..db import SessionLocal
from ..models import Team, User, WalletDevice, WalletPass
from ..security_config import get_secret_key, sign_value
from ..utils.rate_limit import RateLimiter, client_key
from .quizmaster import csrf_valid

logger = logging.getLogger(__name__)

router = APIRouter()
apple_router = APIRouter()

add_limiter = RateLimiter(max_requests=20, window_seconds=60)
service_limiter = RateLimiter(max_requests=120, window_seconds=60)
MAX_DEVICE_ID = 128
MAX_PUSH_TOKEN = 255


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _user(request: Request, db: Session) -> Optional[User]:
    user_id = request.session.get("user_id")
    return db.get(User, user_id) if user_id else None


def _team_page(team_id: int, flag: str = "") -> RedirectResponse:
    suffix = f"?wallet={flag}" if flag else ""
    return RedirectResponse(url=f"/teams/{team_id}{suffix}#wallet", status_code=303)


async def _checked_add(request: Request, team_id: int, db: Session):
    """(user, team) for an allowed add request, else a redirect response."""
    user = _user(request, db)
    if user is None:
        return None, None, RedirectResponse(url=f"/auth/login?next=/teams/{team_id}", status_code=303)
    form = await request.form()
    team = db.get(Team, team_id)
    if not csrf_valid(request, form.get("csrf_token")) or not add_limiter.allow(client_key(request)):
        return None, None, _team_page(team_id, "error")
    if not wallet.can_add(db, user, team):
        return None, None, _team_page(team_id, "error")
    return user, team, None


def _mark_rendered(db: Session, wallet_pass: WalletPass, content: dict) -> None:
    """The content just sent out is the baseline for the next refresh."""
    new_hash = wallet.content_hash(content)
    if wallet_pass.content_hash != new_hash:
        wallet_pass.content_hash = new_hash
        wallet_pass.updated_at = wallet.utcnow()
    news = content.get("news")
    wallet_pass.news_key = news["key"] if news else None


@router.post("/teams/{team_id}/apple")
async def add_apple(request: Request, team_id: int, db: Session = Depends(get_db)):
    if wallet_apple.config() is None:
        return _team_page(team_id, "error")
    user, team, refusal = await _checked_add(request, team_id, db)
    if refusal is not None:
        return refusal
    wallet_pass = wallet.get_or_create(db, user, team)
    wallet_pass.apple = True
    db.commit()
    return RedirectResponse(url=f"/wallet/passes/{wallet_pass.serial}.pkpass?t={download_token(wallet_pass.serial)}",
                            status_code=303)


DOWNLOAD_PURPOSE = "wallet-download"
DOWNLOAD_SECONDS = 600


def download_token(serial: str, now: Optional[float] = None) -> str:
    """Short-lived link to one pass, so the native app can hand it to Safari's "Add to Wallet"
    sheet (Safari has no session cookie). Bound to the serial, valid ten minutes."""
    expires = int((now if now is not None else time.time()) + DOWNLOAD_SECONDS)
    return f"{expires}.{sign_value(get_secret_key(), DOWNLOAD_PURPOSE, f'{serial}:{expires}')[:40]}"


def _download_token_ok(serial: str, token: Optional[str]) -> bool:
    expires, _, signature = (token or "").partition(".")
    if not expires.isdigit() or int(expires) < time.time() or len(signature) != 40:
        return False
    expected = sign_value(get_secret_key(), DOWNLOAD_PURPOSE, f"{serial}:{expires}")[:40]
    return hmac.compare_digest(expected, signature)


@router.get("/passes/{serial}.pkpass")
def download_pkpass(request: Request, serial: str, t: Optional[str] = None, db: Session = Depends(get_db)):
    cfg = wallet_apple.config()
    user = _user(request, db)
    wallet_pass = wallet.find_pass(db, serial)
    if cfg is None or wallet_pass is None or wallet_pass.revoked_at is not None:
        return Response(status_code=404)
    owner = user is not None and wallet_pass.user_id == user.id
    if not owner and not _download_token_ok(serial, t):
        return Response(status_code=404)
    content = wallet.pass_content(db, wallet_pass)
    data = wallet_apple.build_pkpass(cfg, wallet_pass, content)
    _mark_rendered(db, wallet_pass, content)
    db.commit()
    return Response(content=data, media_type=wallet_apple.CONTENT_TYPE, headers={
        "Content-Disposition": 'attachment; filename="leagueledger.pkpass"',
        "Cache-Control": "no-store",
    })


@router.post("/teams/{team_id}/google")
async def add_google(request: Request, team_id: int, db: Session = Depends(get_db)):
    cfg = wallet_google.config()
    if cfg is None:
        return _team_page(team_id, "error")
    user, team, refusal = await _checked_add(request, team_id, db)
    if refusal is not None:
        return refusal
    wallet_pass = wallet.get_or_create(db, user, team)
    wallet_pass.google = True
    content = wallet.pass_content(db, wallet_pass)
    url = wallet_google.save_url(cfg, wallet_pass, content)
    _mark_rendered(db, wallet_pass, content)
    db.commit()
    return RedirectResponse(url=url, status_code=303)


@router.post("/passes/{serial}/remove")
async def remove_pass(request: Request, serial: str, db: Session = Depends(get_db)):
    user = _user(request, db)
    form = await request.form()
    wallet_pass = wallet.find_pass(db, serial)
    if user is None or wallet_pass is None or wallet_pass.user_id != user.id:
        return Response(status_code=404)
    team_id = wallet_pass.team_id
    if not csrf_valid(request, form.get("csrf_token")):
        return _team_page(team_id, "error")
    wallet.revoke(db, wallet_pass)
    db.commit()
    return _team_page(team_id, "removed")


# --- PassKit web service -------------------------------------------------------------------


def _service_pass(request: Request, db: Session, pass_type: str, serial: str) -> Optional[WalletPass]:
    """The pass if the pass type matches and the ApplePass token is right, else None (-> 401)."""
    cfg = wallet_apple.config()
    if cfg is None or pass_type != cfg.pass_type_id:
        return None
    header = request.headers.get("authorization") or ""
    scheme, _, token = header.partition(" ")
    wallet_pass = wallet.find_pass(db, serial)
    if wallet_pass is None or scheme != "ApplePass" or not token:
        return None
    if not hmac.compare_digest(token.strip(), wallet.auth_token(wallet_pass.serial)):
        return None
    return wallet_pass


def _limited(request: Request) -> bool:
    return not service_limiter.allow(client_key(request))


@apple_router.post("/v1/devices/{device_id}/registrations/{pass_type}/{serial}")
async def register_device(request: Request, device_id: str, pass_type: str, serial: str,
                          db: Session = Depends(get_db)):
    if _limited(request):
        return Response(status_code=429)
    wallet_pass = _service_pass(request, db, pass_type, serial)
    if wallet_pass is None:
        return Response(status_code=401)
    try:
        push_token = str((await request.json()).get("pushToken") or "").strip()
    except Exception:
        push_token = ""
    if not push_token or len(push_token) > MAX_PUSH_TOKEN or not device_id or len(device_id) > MAX_DEVICE_ID:
        return Response(status_code=400)
    device = db.query(WalletDevice).filter_by(device_id=device_id, pass_id=wallet_pass.id).first()
    if device is not None:
        if device.push_token != push_token:
            device.push_token = push_token
            db.commit()
        return Response(status_code=200)
    db.add(WalletDevice(device_id=device_id, pass_id=wallet_pass.id, push_token=push_token))
    try:
        db.commit()
    except Exception:  # the same device registered twice at once (two replicas)
        db.rollback()
        return Response(status_code=200)
    return Response(status_code=201)


@apple_router.delete("/v1/devices/{device_id}/registrations/{pass_type}/{serial}")
def unregister_device(request: Request, device_id: str, pass_type: str, serial: str,
                      db: Session = Depends(get_db)):
    if _limited(request):
        return Response(status_code=429)
    wallet_pass = _service_pass(request, db, pass_type, serial)
    if wallet_pass is None:
        return Response(status_code=401)
    db.query(WalletDevice).filter_by(device_id=device_id[:MAX_DEVICE_ID], pass_id=wallet_pass.id).delete(
        synchronize_session=False)
    db.commit()
    return Response(status_code=200)


def _tag(moment: datetime) -> str:
    return moment.strftime("%Y%m%d%H%M%S%f")


@apple_router.get("/v1/devices/{device_id}/registrations/{pass_type}")
def updated_serials(request: Request, device_id: str, pass_type: str, passesUpdatedSince: Optional[str] = None,
                    db: Session = Depends(get_db)):
    """Serials of this device's passes changed since the tag. No auth header here (Apple's protocol):
    the unguessable device library id is the only key, so only serial numbers are returned."""
    if _limited(request):
        return Response(status_code=429)
    cfg = wallet_apple.config()
    if cfg is None or pass_type != cfg.pass_type_id or len(device_id) > MAX_DEVICE_ID:
        return Response(status_code=404)
    query = (db.query(WalletPass).join(WalletDevice, WalletDevice.pass_id == WalletPass.id)
             .filter(WalletDevice.device_id == device_id))
    if passesUpdatedSince:
        try:
            since = datetime.strptime(passesUpdatedSince[:20], "%Y%m%d%H%M%S%f")
            query = query.filter(WalletPass.updated_at > since)
        except ValueError:
            pass
    passes = query.all()
    if not passes:
        return Response(status_code=204)
    last = max(wallet_pass.updated_at for wallet_pass in passes)
    return JSONResponse({"serialNumbers": [wallet_pass.serial for wallet_pass in passes], "lastUpdated": _tag(last)})


@apple_router.get("/v1/passes/{pass_type}/{serial}")
def latest_pass(request: Request, pass_type: str, serial: str, db: Session = Depends(get_db)):
    if _limited(request):
        return Response(status_code=429)
    wallet_pass = _service_pass(request, db, pass_type, serial)
    if wallet_pass is None:
        return Response(status_code=401)
    modified = wallet_pass.updated_at.replace(tzinfo=timezone.utc, microsecond=0)
    since = request.headers.get("if-modified-since")
    if since:
        try:
            if parsedate_to_datetime(since) >= modified:
                return Response(status_code=304)
        except (TypeError, ValueError):
            pass
    content = wallet.pass_content(db, wallet_pass)
    data = wallet_apple.build_pkpass(wallet_apple.config(), wallet_pass, content)
    return Response(content=data, media_type=wallet_apple.CONTENT_TYPE, headers={
        "Last-Modified": format_datetime(modified, usegmt=True),
        "Cache-Control": "no-store",
    })


@apple_router.post("/v1/log")
async def device_log(request: Request):
    if _limited(request):
        return Response(status_code=429)
    try:
        logs = (await request.json()).get("logs") or []
        for line in logs[:20]:
            logger.info("PassKit device log: %s", str(line)[:300])
    except Exception:
        pass
    return Response(status_code=200)
