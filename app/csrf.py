"""CSRF protection for cookie-authenticated, state-changing requests.

LeagueLedger renders plain HTML forms (Jinja) and a few ``fetch`` calls, all
same-origin. Instead of threading a token through every template we verify the
request's ``Origin`` header (falling back to ``Referer``), as recommended by the
OWASP CSRF cheat sheet. Combined with the ``SameSite=Lax`` session cookie this
blocks cross-site form posts and credentialed cross-origin ``fetch`` calls.

Rules for POST/PUT/PATCH/DELETE requests that carry the session cookie:
  * ``Origin`` (or, if absent, the origin of ``Referer``) must be the request's
    own host or one of the configured trusted origins.
  * If neither header gives a usable origin (``Origin: null`` after a
    ``no-referrer`` page), ``Sec-Fetch-Site: same-origin`` is accepted; it is
    set by the browser and cannot be forged by a page.
  * Otherwise the request is rejected (fail closed).
Requests without the session cookie cannot ride on a victim's login and are
passed through unchanged (e.g. future server-to-server webhooks).

``exempt_paths`` lists endpoints that legitimately receive cross-site POSTs and
never read or change the session, e.g. Sign in with Apple's ``form_post``
callback (it only seals the fields and redirects to a GET on our own origin).
"""
from __future__ import annotations

import logging
from typing import Iterable, Optional
from urllib.parse import urlsplit

from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

logger = logging.getLogger(__name__)

UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def _origin(value: str) -> Optional[str]:
    parts = urlsplit(value)
    if not parts.scheme or not parts.netloc:
        return None
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}"


class OriginCheckMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        trusted_origins: Iterable[str] = (),
        session_cookie: str = "session",
        exempt_paths: Iterable[str] = (),
    ) -> None:
        self.app = app
        self.exempt_paths = frozenset(exempt_paths)
        self.trusted_origins = {o.lower().rstrip("/") for o in trusted_origins}
        self.session_cookie = session_cookie

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope["method"] not in UNSAFE_METHODS
            or scope.get("path") in self.exempt_paths
        ):
            await self.app(scope, receive, send)
            return

        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        if not self._has_session_cookie(headers.get("cookie", "")):
            await self.app(scope, receive, send)
            return

        source = headers.get("origin")
        if not source or source == "null":
            referer = headers.get("referer")
            source = _origin(referer) if referer else None

        if source and self._is_trusted(source, headers):
            await self.app(scope, receive, send)
            return

        # Pages served with ``Referrer-Policy: no-referrer`` (invitation links,
        # booking pages) make browsers post ``Origin: null`` and no Referer even
        # for same-origin forms. Fetch Metadata tells us the truth there: the
        # browser sets ``Sec-Fetch-Site`` itself and pages cannot forge it.
        if source is None and headers.get("sec-fetch-site") == "same-origin":
            await self.app(scope, receive, send)
            return

        logger.warning(
            "Blocked cross-site %s %s (origin=%r)", scope["method"], scope.get("path"), source
        )
        response = PlainTextResponse("CSRF check failed: cross-site request blocked.", status_code=403)
        await response(scope, receive, send)

    def _has_session_cookie(self, cookie_header: str) -> bool:
        for part in cookie_header.split(";"):
            name = part.split("=", 1)[0].strip()
            if name == self.session_cookie:
                return True
        return False

    def _is_trusted(self, origin: str, headers: dict) -> bool:
        origin = origin.lower().rstrip("/")
        if origin in self.trusted_origins:
            return True
        # Same host as the request itself. The Host header of a browser request
        # cannot be chosen by a cross-site attacker. Scheme is ignored because
        # TLS is usually terminated by the reverse proxy.
        netloc = urlsplit(origin).netloc
        host = headers.get("host", "").lower()
        forwarded_host = headers.get("x-forwarded-host", "").split(",")[0].strip().lower()
        return bool(netloc) and netloc in {host, forwarded_host} - {""}
