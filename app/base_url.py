"""The app's public base URL, resolved the same way everywhere (#299).

``LEAGUELEDGER_BASE_URL`` is the public origin of the installation (``APP_BASE_URL``
is the older name and still read). Links that leave the app (QR codes, e-mails,
calendar feeds, OAuth callbacks) must be built from it: behind a TLS-terminating
ingress the request URL is ``http://`` and may carry an internal host.

Without configuration the request's own URL is used, so a self-hosted or local
installation links to itself. Code without a request (mails sent from a job)
falls back to ``DEV_BASE_URL``.
"""
from __future__ import annotations

import os

DEV_BASE_URL = "http://localhost:8000"


def configured_base_url() -> str:
    """The configured public base URL without a trailing slash, or ``""``."""
    return (os.getenv("LEAGUELEDGER_BASE_URL") or os.getenv("APP_BASE_URL") or "").strip().rstrip("/")


def public_base_url(request=None) -> str:
    """Configured base URL, else the request's own, else ``DEV_BASE_URL``."""
    configured = configured_base_url()
    if configured:
        return configured
    if request is not None:
        return str(request.base_url).rstrip("/")
    return DEV_BASE_URL
