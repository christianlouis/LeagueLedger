"""Optional error monitoring with Sentry.

Sentry is only initialised when ``SENTRY_DSN`` is set; without it this module
does nothing (no SDK client, no network traffic).

Environment variables:

    SENTRY_DSN                  Project DSN. Empty/unset disables Sentry.
    SENTRY_ENVIRONMENT          Defaults to LEAGUELEDGER_ENV ("production").
    SENTRY_TRACES_SAMPLE_RATE   Share of requests sent as performance traces,
                                0.0-1.0. Defaults to 0 (errors only).

Privacy: ``send_default_pii`` is off, request bodies and stack-frame local
variables (which hold the raw ASGI scope incl. headers) are never attached,
and ``scrub_event`` removes cookies, form/JSON bodies, query strings,
credential headers and frame variables before an event leaves the process.
"""

from __future__ import annotations

import logging
import os
from typing import Any

logger = logging.getLogger(__name__)

# Header names (lower-case) whose values must never reach Sentry.
SENSITIVE_HEADERS = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "cookie",
        "set-cookie",
        "x-api-key",
        "x-csrf-token",
        "x-csrftoken",
        "x-webhook-secret",
        "x-hub-signature",
        "x-hub-signature-256",
    }
)
REDACTED = "[Filtered]"


def _traces_sample_rate() -> float:
    raw = os.getenv("SENTRY_TRACES_SAMPLE_RATE", "").strip()
    if not raw:
        return 0.0
    try:
        rate = float(raw)
    except ValueError:
        logger.warning("Ignoring invalid SENTRY_TRACES_SAMPLE_RATE=%r; using 0", raw)
        return 0.0
    return min(max(rate, 0.0), 1.0)


def _environment() -> str:
    explicit = os.getenv("SENTRY_ENVIRONMENT", "").strip()
    if explicit:
        return explicit
    return os.getenv("LEAGUELEDGER_ENV", "production").strip().lower() or "production"


def scrub_event(event: dict[str, Any], hint: dict[str, Any] | None = None) -> dict[str, Any]:
    """``before_send`` hook: strip cookies, bodies and credentials from an event."""
    request = event.get("request")
    if isinstance(request, dict):
        request.pop("cookies", None)
        request.pop("data", None)
        request.pop("query_string", None)
        headers = request.get("headers")
        if isinstance(headers, dict):
            request["headers"] = {
                name: (REDACTED if name.lower() in SENSITIVE_HEADERS else value)
                for name, value in headers.items()
            }
        elif isinstance(headers, list):
            request["headers"] = [
                [name, REDACTED if str(name).lower() in SENSITIVE_HEADERS else value]
                for name, value in headers
            ]
    for container in (event.get("exception"), event.get("threads")):
        values = container.get("values") if isinstance(container, dict) else None
        for value in values or []:
            frames = ((value or {}).get("stacktrace") or {}).get("frames") or []
            for frame in frames:
                if isinstance(frame, dict):
                    frame.pop("vars", None)
    user = event.get("user")
    if isinstance(user, dict):
        # Keep only the opaque id; no e-mail, username or IP address.
        event["user"] = {"id": user["id"]} if "id" in user else {}
    return event


def init_sentry() -> bool:
    """Initialise Sentry if ``SENTRY_DSN`` is set. Returns True when enabled."""
    dsn = os.getenv("SENTRY_DSN", "").strip()
    if not dsn:
        return False

    import sentry_sdk
    from sentry_sdk.integrations.fastapi import FastApiIntegration
    from sentry_sdk.integrations.starlette import StarletteIntegration

    environment = _environment()
    sentry_sdk.init(
        dsn=dsn,
        environment=environment,
        traces_sample_rate=_traces_sample_rate(),
        send_default_pii=False,
        max_request_body_size="never",
        include_local_variables=False,
        before_send=scrub_event,
        before_send_transaction=scrub_event,
        integrations=[StarletteIntegration(), FastApiIntegration()],
    )
    logger.info("Sentry error monitoring enabled (environment=%s)", environment)
    return True
