"""Pub showcase on the pub's own domain, e.g. ``quiz.irish-rover.de``.

The pub points a CNAME at LeagueLedger. Cloudflare for SaaS terminates TLS
for the custom hostname and a small Worker (``integrations/cloudflare``)
forwards the request to ``app.leagueledger.net`` with the original host in
``X-LL-Pub-Host`` (and, if configured, a shared secret). A request that
arrives with the custom host directly in ``Host`` works the same way.

On a pub domain:

* ``/`` shows the pub's showcase page (``/pubs/<slug>``),
* public read-only pages (league table, night pages, share images, static
  files, embed, public API) are served as they are, under the pub's domain,
* everything else (login, quizmaster, admin, check-in, ...) redirects to the
  main LeagueLedger address: sessions, OAuth callbacks and CSRF checks only
  ever run there.

Switched on with ``CUSTOM_DOMAINS_ENABLED``. Unknown hosts are left alone.
"""
from __future__ import annotations

import os
import re
import secrets
import threading
import time
from typing import Dict, Optional
from urllib.parse import urlparse

from starlette.datastructures import Headers
from starlette.responses import RedirectResponse
from starlette.types import ASGIApp, Receive, Scope, Send

PUB_HOST_HEADER = "x-ll-pub-host"
PROXY_SECRET_HEADER = "x-ll-proxy-secret"
CACHE_SECONDS = 60

# Read-only public pages that may be shown under a pub's domain.
PUBLIC_PREFIXES = (
    "/pubs/", "/leagues/", "/leaderboard/nights/", "/static/", "/embed/", "/api/public/",
    "/healthz", "/livez", "/favicon", "/robots.txt",
)
SAFE_METHODS = {"GET", "HEAD"}


def enabled() -> bool:
    return os.getenv("CUSTOM_DOMAINS_ENABLED", "").strip().lower() in {"1", "true", "yes", "on"}


def proxy_secret() -> str:
    return os.getenv("CUSTOM_DOMAIN_PROXY_SECRET", "").strip()


def cname_target() -> str:
    """Where a pub points its CNAME (Cloudflare for SaaS fallback origin)."""
    return os.getenv("CUSTOM_DOMAIN_CNAME_TARGET", "pubs.leagueledger.net").strip()


def canonical_base() -> str:
    from .security_config import get_base_url
    return get_base_url()


def canonical_host() -> str:
    return (urlparse(canonical_base()).hostname or "").lower()


class DomainDirectory:
    """``custom_domain -> pub slug`` for active pubs, cached for ``CACHE_SECONDS``."""

    def __init__(self, session_factory=None):
        self._session_factory = session_factory
        self._lock = threading.Lock()
        self._loaded_at = 0.0
        self._domains: Dict[str, str] = {}

    def _factory(self):
        if self._session_factory is not None:
            return self._session_factory
        from .db import SessionLocal
        return SessionLocal

    def invalidate(self) -> None:
        with self._lock:
            self._loaded_at = 0.0

    def slug_for(self, host: str) -> Optional[str]:
        now = time.monotonic()
        with self._lock:
            fresh = now - self._loaded_at < CACHE_SECONDS
            domains = self._domains
        if not fresh:
            domains = self._load()
            with self._lock:
                self._domains, self._loaded_at = domains, now
        return domains.get(host)

    def _load(self) -> Dict[str, str]:
        from .models import Pub
        db = self._factory()()
        try:
            rows = (db.query(Pub.custom_domain, Pub.slug)
                    .filter(Pub.custom_domain != None, Pub.is_active == True)  # noqa: E711,E712
                    .all())
            return {domain.lower(): slug for domain, slug in rows if domain}
        except Exception:  # database down: serve the main site, never fail requests here
            return self._domains
        finally:
            db.close()


directory = DomainDirectory()


def request_host(headers: Headers) -> tuple:
    """(host, via_proxy): the custom host from the Worker header if trusted, else ``Host``."""
    forwarded = (headers.get(PUB_HOST_HEADER) or "").strip().lower()
    if forwarded:
        secret = proxy_secret()
        if not secret or secrets.compare_digest(secret, headers.get(PROXY_SECRET_HEADER) or ""):
            return forwarded.split(":")[0], True
    return (headers.get("host") or "").strip().lower().split(":")[0], False


TEAM_PAGE = re.compile(r"^/teams/\d+/?$")  # team profile only, not join/approve links


def is_public_path(path: str) -> bool:
    return path == "/" or path.startswith(PUBLIC_PREFIXES) or bool(TEAM_PAGE.match(path))


class CustomDomainMiddleware:
    """Pure ASGI middleware: serve a pub's showcase under its own domain (see module doc)."""

    def __init__(self, app: ASGIApp, domains: Optional[DomainDirectory] = None,
                 force_enabled: Optional[bool] = None) -> None:
        self.app = app
        self.domains = domains or directory
        self.force_enabled = force_enabled

    def _enabled(self) -> bool:
        return enabled() if self.force_enabled is None else self.force_enabled

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not self._enabled():
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        host, via_proxy = request_host(headers)
        if not host or host == canonical_host() or host in {"localhost", "127.0.0.1", "testserver"}:
            await self.app(scope, receive, send)
            return
        slug = self.domains.slug_for(host)
        if slug is None:
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "/")
        if scope.get("method") not in SAFE_METHODS or not is_public_path(path):
            query = scope.get("query_string", b"").decode("latin-1")
            target = canonical_base() + path + (f"?{query}" if query else "")
            await RedirectResponse(target, status_code=302)(scope, receive, send)
            return

        scope = dict(scope)
        if path == "/":
            scope["path"] = f"/pubs/{slug}"
            scope["raw_path"] = scope["path"].encode()
        if via_proxy:
            # Links, canonical URLs and share-image URLs use the pub's domain.
            scope["headers"] = [(k, v) for k, v in scope["headers"] if k not in (b"host", PUB_HOST_HEADER.encode(),
                                                                                  PROXY_SECRET_HEADER.encode())]
            scope["headers"].append((b"host", host.encode()))
            scope["scheme"] = "https"
        state = dict(scope.get("state") or {})
        state["pub_domain"] = host
        state["pub_domain_slug"] = slug
        scope["state"] = state
        await self.app(scope, receive, send)
