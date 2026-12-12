"""Installable app (#181): web manifest, service worker, offline page, push opt-in.

* ``/manifest.webmanifest`` - stable root path, ``application/manifest+json``.
* ``/sw.js`` - the service worker, served from the root so its scope is the
  whole site. Its cache name carries a hash of the worker and the app-shell
  files, so every deploy that changes them starts a fresh cache.
* ``/offline`` - shown by the worker when a page cannot be loaded. It is
  anonymous on purpose: the worker fetches it (and the scan page) without
  cookies, so no personal HTML ever lands in the cache.
* ``/push/*`` - opt-in Web Push per device (app/web_push.py), only when the
  VAPID keys are configured.
"""
from __future__ import annotations

import hashlib
import json
from functools import lru_cache
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from sqlalchemy.orm import Session

from .. import web_push
from ..db import get_db
from ..i18n import request_language, translate
from ..models import User
from ..templates_config import templates

router = APIRouter()

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
SW_SOURCE = STATIC_DIR / "js" / "sw.js"

# Theme colours from the KDQ tokens in static/css/styles.css.
THEME_COLOR = "#123c30"       # --kdq-forest (header)
BACKGROUND_COLOR = "#faf6e9"  # --kdq-paper (page background)

# Cached by the service worker on install (pages fetched without cookies).
SHELL_PAGES = ("/offline", "/dashboard/scan")
# Referenced with ``static_url()`` in the templates: cached under the same ?v=<hash> URL.
SHELL_ASSETS_HASHED = (
    "css/tailwind.min.css",
    "css/styles.css",
    "js/main.js",
    "js/pwa.js",
    "js/scan-queue.js",
    "js/qr-scanner.js",
    "vendor/html5-qrcode/2.3.8/html5-qrcode.min.js",
)
# Referenced with plain ``url_for('static')`` (or from a stylesheet).
SHELL_ASSETS_PLAIN = (
    "images/logos/monogram.png",
    "images/pwa/icon-192.png",
    "fonts/dm-sans-latin.woff2",
    "fonts/dm-serif-text-latin.woff2",
    "vendor/fontawesome-free/6.7.2/css/all.min.css",
    "vendor/fontawesome-free/6.7.2/webfonts/fa-solid-900.woff2",
)


def shell_asset_urls() -> list[str]:
    from ..templates_config import _static_hash

    urls = []
    for path in SHELL_ASSETS_HASHED:
        digest = _static_hash(path)
        urls.append(f"/static/{path}?v={digest}" if digest else f"/static/{path}")
    urls.extend(f"/static/{path}" for path in SHELL_ASSETS_PLAIN)
    return urls


def manifest(lang: str) -> dict:
    return {
        "id": "/",
        "name": "LeagueLedger",
        "short_name": "LeagueLedger",
        "description": translate("Track your pub quiz team's progress.", lang),
        "lang": lang,
        "dir": "ltr",
        "start_url": "/dashboard?source=pwa",
        "scope": "/",
        "display": "standalone",
        "orientation": "portrait",
        "theme_color": THEME_COLOR,
        "background_color": BACKGROUND_COLOR,
        "categories": ["entertainment", "games", "social"],
        "icons": [
            {"src": "/static/images/pwa/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
            {"src": "/static/images/pwa/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
            {"src": "/static/images/pwa/icon-maskable-512.png", "sizes": "512x512", "type": "image/png",
             "purpose": "maskable"},
        ],
        "shortcuts": [
            {"name": translate("Scan QR Code", lang), "short_name": translate("Scan", lang),
             "url": "/dashboard/scan?source=pwa",
             "icons": [{"src": "/static/images/pwa/icon-192.png", "sizes": "192x192", "type": "image/png"}]},
            {"name": translate("Leaderboard", lang), "url": "/leaderboard?source=pwa"},
        ],
    }


@router.get("/manifest.webmanifest", include_in_schema=False)
def web_manifest(request: Request):
    lang = request_language(request)
    return Response(
        json.dumps(manifest(lang), ensure_ascii=False),
        media_type="application/manifest+json",
        headers={"Cache-Control": "public, max-age=3600", "Vary": "Accept-Language, Cookie"},
    )


@lru_cache(maxsize=1)
def service_worker_source() -> str:
    source = SW_SOURCE.read_text(encoding="utf-8")
    assets = shell_asset_urls()
    digest = hashlib.sha256(source.encode("utf-8"))
    for url in assets:
        digest.update(url.encode("utf-8"))
    version = digest.hexdigest()[:12]
    return (source
            .replace("__SW_VERSION__", version)
            .replace("__SHELL_PAGES__", json.dumps(list(SHELL_PAGES)))
            .replace("__SHELL_ASSETS__", json.dumps(assets)))


@router.get("/sw.js", include_in_schema=False)
def service_worker():
    # Never cached by the HTTP cache: browsers must see a new deploy right away.
    return Response(
        service_worker_source(),
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache, max-age=0", "Service-Worker-Allowed": "/"},
    )


@router.get("/offline", response_class=HTMLResponse, include_in_schema=False)
def offline_page(request: Request):
    # Anonymous on purpose (the worker caches it): no user in the context.
    return templates.TemplateResponse("offline.html", {"request": request, "user": None})


# --------------------------------------------------------------------------- #
# Push opt-in
# --------------------------------------------------------------------------- #

def _user(request: Request, db: Session):
    user_id = request.session.get("user_id")
    user = db.get(User, user_id) if user_id else None
    return user if user is not None and user.is_active is not False else None


@router.get("/push/config", include_in_schema=False)
def push_config():
    return JSONResponse({"enabled": web_push.push_enabled(), "public_key": web_push.public_key()},
                        headers={"Cache-Control": "no-store"})


async def _json(request: Request):
    try:
        data = await request.json()
    except Exception:
        return None
    return data if isinstance(data, dict) else None


@router.post("/push/subscribe", include_in_schema=False)
async def push_subscribe(request: Request, db: Session = Depends(get_db)):
    if not web_push.push_enabled():
        return JSONResponse({"status": "disabled"}, status_code=404)
    user = _user(request, db)
    if user is None:
        return JSONResponse({"status": "login_required"}, status_code=401)
    data = await _json(request)
    try:
        web_push.save_subscription(db, user, (data or {}).get("subscription"))
    except web_push.InvalidSubscription:
        db.rollback()
        return JSONResponse({"status": "invalid"}, status_code=400)
    db.commit()
    return JSONResponse({"status": "subscribed"})


@router.post("/push/unsubscribe", include_in_schema=False)
async def push_unsubscribe(request: Request, db: Session = Depends(get_db)):
    user = _user(request, db)
    if user is None:
        return JSONResponse({"status": "login_required"}, status_code=401)
    data = await _json(request) or {}
    web_push.delete_subscription(db, user, data.get("endpoint"))
    db.commit()
    return JSONResponse({"status": "unsubscribed"})
