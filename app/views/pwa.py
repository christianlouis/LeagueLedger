"""Progressive Web App: manifest, service worker and offline pages (#181).

* ``GET /manifest.webmanifest`` - the Web App Manifest in the visitor's language.
* ``GET /sw.js`` - the service worker, served from the root so its scope is
  the whole site. Its cache name carries a hash of every precached asset, so
  each deploy that changes one of them installs a fresh cache and drops the old.
* ``GET /offline`` and ``GET /offline/scan`` - pages the service worker keeps
  for when the network is gone. They are rendered without a user, so nothing
  personal ends up in the cache.

Only static files and these two offline pages are ever cached. Every other page
goes to the network, so no league data, profile or admin page is stored on the
device (shared phones in a pub).
"""
from __future__ import annotations

import hashlib
import json
from functools import lru_cache
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from ..i18n import request_language, translate
from ..templates_config import _static_hash, templates

router = APIRouter()

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
SW_TEMPLATE = STATIC_DIR / "js" / "sw.js"

# KDQ design tokens (app/static/css/styles.css): forest header, paper background.
THEME_COLOR = "#123c30"
BACKGROUND_COLOR = "#faf6e9"

# Static files the offline pages need. Versioned exactly like static_url() so the
# cached URLs are the ones the offline pages reference.
PRECACHE_STATIC = (
    "css/tailwind.min.css",
    "css/styles.css",
    "js/main.js",
    "js/pwa.js",
    "js/app-nav.js",
    "js/qr-scan.js",
    "vendor/html5-qrcode/2.3.8/html5-qrcode.min.js",
    "vendor/fontawesome-free/6.7.2/css/all.min.css",
    "vendor/fontawesome-free/6.7.2/webfonts/fa-solid-900.woff2",
    "fonts/dm-sans-latin.woff2",
    "fonts/dm-serif-text-latin.woff2",
    "images/logos/monogram.png",
    "images/favicon/android-chrome-192x192.png",
)
OFFLINE_PAGES = ("/offline", "/offline/scan")

NO_CACHE = {"Cache-Control": "no-cache"}


def _versioned(path: str) -> str:
    digest = _static_hash(path)
    return f"/static/{path}?v={digest}" if digest else f"/static/{path}"


@lru_cache(maxsize=1)
def service_worker_source() -> str:
    """The service worker with its precache list and cache version filled in."""
    # Both spellings: templates use static_url() (versioned) for our own files but
    # plain url_for() for vendor CSS, fonts and the logo, and CSS loads webfonts
    # by relative, unversioned URLs.
    precache = []
    for path in PRECACHE_STATIC:
        if (STATIC_DIR / path).is_file():
            precache += [_versioned(path), f"/static/{path}"]
    template = SW_TEMPLATE.read_text(encoding="utf-8")
    version = hashlib.sha256(
        (template + "\n".join(precache)).encode("utf-8")
    ).hexdigest()[:12]
    return (
        template.replace("__SW_VERSION__", version)
        .replace("__PRECACHE_STATIC__", json.dumps(precache))
        .replace("__OFFLINE_PAGES__", json.dumps(list(OFFLINE_PAGES)))
    )


def build_manifest(lang: str) -> dict:
    t = lambda message: translate(message, lang)  # noqa: E731
    icons = []
    for size in (192, 512):
        src = f"/static/images/favicon/android-chrome-{size}x{size}.png"
        # The monogram sits well inside the 80 % safe zone, so the same file
        # works as a maskable (adaptive) icon on Android.
        icons.append({"src": src, "sizes": f"{size}x{size}", "type": "image/png", "purpose": "any"})
        icons.append({"src": src, "sizes": f"{size}x{size}", "type": "image/png", "purpose": "maskable"})
    return {
        "id": "/",
        "name": "LeagueLedger",
        "short_name": "LeagueLedger",
        "description": t("Your pub quiz league: tables, teams and QR points."),
        "lang": lang,
        "dir": "ltr",
        "start_url": "/?source=pwa",
        "scope": "/",
        "display": "standalone",
        "orientation": "portrait",
        "theme_color": THEME_COLOR,
        "background_color": BACKGROUND_COLOR,
        "categories": ["entertainment", "games", "sports"],
        "icons": icons,
        "shortcuts": [
            {
                "name": t("Scan QR Code"),
                "url": "/dashboard/scan?source=pwa",
                "icons": [{"src": icons[0]["src"], "sizes": "192x192"}],
            },
            {
                "name": t("Leaderboard"),
                "url": "/leaderboard?source=pwa",
                "icons": [{"src": icons[0]["src"], "sizes": "192x192"}],
            },
        ],
    }


@router.get("/manifest.webmanifest", include_in_schema=False)
def manifest(request: Request) -> Response:
    body = json.dumps(build_manifest(request_language(request)), ensure_ascii=False)
    return Response(
        body,
        media_type="application/manifest+json",
        # Cloudflare must not hand a German manifest to an English visitor.
        headers={"Cache-Control": "no-cache", "Vary": "Cookie, Accept-Language"},
    )


@router.get("/sw.js", include_in_schema=False)
def service_worker() -> Response:
    return Response(
        service_worker_source(),
        media_type="application/javascript",
        headers={**NO_CACHE, "Service-Worker-Allowed": "/"},
    )


@router.get("/offline", response_class=HTMLResponse, include_in_schema=False)
def offline_page(request: Request):
    return templates.TemplateResponse(
        "offline.html", {"request": request, "user": None}, headers=NO_CACHE
    )


@router.get("/offline/scan", response_class=HTMLResponse, include_in_schema=False)
def offline_scan_page(request: Request):
    """The scanner without a user, so the service worker can keep it for offline scans."""
    return templates.TemplateResponse(
        "scan_qr.html", {"request": request, "user": None, "offline_copy": True}, headers=NO_CACHE
    )
