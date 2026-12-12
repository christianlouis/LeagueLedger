"""Security response headers, above all a strict Content-Security-Policy.

Every third-party script/stylesheet is self-hosted under ``app/static/vendor``
(see VENDOR.md there), so scripts and styles only ever come from our own
origin. The remaining inline ``<script>``/``<style>`` blocks in the templates
carry a per-request nonce: ``<script nonce="{{ csp_nonce() }}">``. Inline
event handler attributes (``onclick=...``) are not allowed; use
``data-autosubmit`` / ``data-confirm`` (handled in static/js/main.js) or
``addEventListener`` in a nonced block instead.

The embeddable league table (``/embed/...``) is shown inside an iframe on pub
websites (WordPress plugin), so only those paths may be framed by any site;
every other page refuses framing.
"""
from __future__ import annotations

import re
import secrets
from typing import Iterable
from urllib.parse import urlsplit

from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# Paths that third-party sites may embed in an <iframe>.
FRAMEABLE_PREFIXES = ("/embed/",)

NONCE_STATE_KEY = "csp_nonce"

SOCIAL_FRAME_SOURCES = ("https://www.instagram.com", "https://www.facebook.com")


FORM_ACTION_STATE_KEY = "csp_form_action"
_SOURCE_RE = re.compile(r"^https?://[A-Za-z0-9.\-\[\]:]+$")


def form_action_source(url: str) -> str:
    """CSP source ``http(s)://host[:port]`` for a redirect target, "" for anything else."""
    parts = urlsplit(url or "")
    source = f"{parts.scheme.lower()}://{parts.netloc}"
    return source if _SOURCE_RE.match(source) else ""


def build_csp(nonce: str, frameable: bool = False, form_action: Iterable[str] = ()) -> str:
    directives = [
        "default-src 'self'",
        f"script-src 'self' 'nonce-{nonce}'",
        f"style-src 'self' 'nonce-{nonce}'",
        # style="..." attributes (dynamic league brand colours, OAuth button
        # colours, progress bars). They cannot run script; CSS3 browsers apply
        # this instead of style-src for attributes only.
        "style-src-attr 'unsafe-inline'",
        # data:/blob: for QR codes and the scanner's camera snapshots; https:
        # for profile pictures hosted by the OAuth providers (user.picture).
        "img-src 'self' data: blob: https:",
        "font-src 'self'",
        "connect-src 'self'",
        "media-src 'self' blob:",
        # Pub showcase pages embed Instagram/Facebook posts and the Facebook
        # page plugin, only after the visitor clicks "load" (see main.js).
        "frame-src 'self' " + " ".join(SOCIAL_FRAME_SOURCES),
        "object-src 'none'",
        "base-uri 'self'",
        # OAuth logins start with a GET link to /auth/oauth-login/<provider>,
        # no form posts to the identity provider. The MCP consent page (#178)
        # adds the client's redirect origin: browsers apply form-action to the
        # redirect after the form post as well.
        " ".join(["form-action 'self'", *[src for src in form_action if _SOURCE_RE.match(src)]]),
        "frame-ancestors *" if frameable else "frame-ancestors 'none'",
    ]
    return "; ".join(directives)


def get_csp_nonce(request: Request | None) -> str:
    """The nonce of the current request ("" outside the middleware, e.g. bare test apps)."""
    if request is None:
        return ""
    return getattr(request.state, NONCE_STATE_KEY, "") or ""


class SecurityHeadersMiddleware:
    """Pure ASGI middleware: per-request CSP nonce plus security headers."""

    def __init__(self, app: ASGIApp, frameable_prefixes: Iterable[str] = FRAMEABLE_PREFIXES) -> None:
        self.app = app
        self.frameable_prefixes = tuple(frameable_prefixes)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        nonce = secrets.token_urlsafe(18)
        scope.setdefault("state", {})[NONCE_STATE_KEY] = nonce
        frameable = scope.get("path", "").startswith(self.frameable_prefixes)

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                extra = scope["state"].get(FORM_ACTION_STATE_KEY) or ()
                headers["Content-Security-Policy"] = build_csp(nonce, frameable, extra)
                if not frameable:
                    headers["X-Frame-Options"] = "DENY"
                headers.setdefault("X-Content-Type-Options", "nosniff")
                headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
            await send(message)

        await self.app(scope, receive, send_with_headers)
