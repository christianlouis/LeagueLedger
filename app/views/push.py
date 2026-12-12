"""Web Push opt-in per device (#279): /push/config, /push/subscribe, /push/unsubscribe.

The browser asks for permission and creates the subscription itself
(static/js/pwa.js); these endpoints only store or forget it for the signed-in
user. State-changing requests are covered by the Origin check (app/csrf.py).
"""
import json

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from .. import push
from ..db import get_db
from ..models import User

router = APIRouter()

MAX_BODY = 4096
NO_STORE = {"Cache-Control": "no-store"}


def _user(request: Request, db: Session):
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


@router.get("/config", include_in_schema=False)
def push_config(request: Request, db: Session = Depends(get_db)):
    user = _user(request, db)
    return JSONResponse({
        "enabled": push.enabled(),
        "publicKey": push.public_key() if push.enabled() else "",
        "signedIn": user is not None,
        "subscribed": bool(user and push.has_subscription(db, user.id)),
    }, headers=NO_STORE)


@router.post("/subscribe", include_in_schema=False)
async def push_subscribe(request: Request, db: Session = Depends(get_db)):
    user = _user(request, db)
    if user is None:
        return JSONResponse({"error": "login required"}, status_code=401, headers=NO_STORE)
    if not push.enabled():
        return JSONResponse({"error": "push disabled"}, status_code=503, headers=NO_STORE)
    data = await _json(request)
    try:
        push.save_subscription(db, user, data, request.headers.get("user-agent"))
    except push.InvalidSubscription as exc:
        return JSONResponse({"error": str(exc)}, status_code=400, headers=NO_STORE)
    return JSONResponse({"ok": True}, headers=NO_STORE)


@router.post("/unsubscribe", include_in_schema=False)
async def push_unsubscribe(request: Request, db: Session = Depends(get_db)):
    user = _user(request, db)
    if user is None:
        return JSONResponse({"error": "login required"}, status_code=401, headers=NO_STORE)
    data = await _json(request) or {}
    endpoint = data.get("endpoint") if isinstance(data, dict) else None
    removed = push.remove_subscription(db, user, endpoint if isinstance(endpoint, str) else None)
    return JSONResponse({"ok": True, "removed": removed}, headers=NO_STORE)
