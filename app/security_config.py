"""Central security configuration helpers.

Everything security-relevant that is read from the environment lives here so
it can be validated once at startup and tested in isolation.

Environment variables:
    LEAGUELEDGER_ENV        "production" (default) or "development"/"test".
                            Anything other than development/test is treated
                            as production, so a missing value fails closed.
    SECRET_KEY              Session/signing key. Required in production
                            (min. 32 characters, no known placeholder).
    LEAGUELEDGER_BASE_URL   Public base URL; its origin is always trusted.
    CORS_ALLOWED_ORIGINS    Comma-separated list of extra trusted origins.
    SESSION_COOKIE_SECURE   "true"/"false"; defaults to true when the base URL
                            uses https.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import secrets
from typing import List, Optional
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

MIN_SECRET_KEY_LENGTH = 32

# Values that have shipped in this repository (code, docs, templates) and must
# never be accepted as a real key.
KNOWN_PLACEHOLDER_KEYS = {
    "a-very-secure-secret-key-for-development",
    "CHANGE_THIS_TO_A_STRONG_SECRET_KEY_IN_PRODUCTION",
    "demo-secret-key-replace-in-production-e8a1b2c3d4e5f6",
    "your-secure-secret-key",
}

_DEV_ENVIRONMENTS = {"development", "dev", "test", "testing", "local"}


class InsecureConfigurationError(RuntimeError):
    """Raised when the app would start with an insecure configuration."""


def get_environment() -> str:
    return os.getenv("LEAGUELEDGER_ENV", "production").strip().lower() or "production"


def is_production() -> bool:
    return get_environment() not in _DEV_ENVIRONMENTS


def load_secret_key() -> str:
    """Return the configured SECRET_KEY or fail closed in production.

    In development/test a random per-process key is generated (sessions do not
    survive a restart, which is fine locally). There is no hardcoded fallback.
    """
    key = os.getenv("SECRET_KEY", "").strip()
    problem: Optional[str] = None
    if not key:
        problem = "SECRET_KEY is not set"
    elif key in KNOWN_PLACEHOLDER_KEYS:
        problem = "SECRET_KEY uses a published placeholder value"
    elif len(key) < MIN_SECRET_KEY_LENGTH:
        problem = f"SECRET_KEY is shorter than {MIN_SECRET_KEY_LENGTH} characters"

    if problem is None:
        return key

    if is_production():
        raise InsecureConfigurationError(
            f"{problem}. Refusing to start in production. Generate one with "
            "`python -c \"import secrets; print(secrets.token_urlsafe(48))\"` "
            "or set LEAGUELEDGER_ENV=development for local work."
        )

    logger.warning("%s; using a random per-process key (%s mode).", problem, get_environment())
    return secrets.token_urlsafe(48)


_secret_key_cache: Optional[str] = None


def get_secret_key() -> str:
    """Process-wide secret key (validated once, then cached)."""
    global _secret_key_cache
    if _secret_key_cache is None:
        _secret_key_cache = load_secret_key()
    return _secret_key_cache


def reset_secret_key_cache() -> None:
    """Testing hook: forget the cached key so the env is re-read."""
    global _secret_key_cache
    _secret_key_cache = None


def get_base_url() -> str:
    return os.getenv("LEAGUELEDGER_BASE_URL", "https://rover.leagueledger.net").rstrip("/")


def public_base_url(request=None) -> str:
    """Public address for links printed on QR codes and pages.

    ``LEAGUELEDGER_BASE_URL`` when set; otherwise the address the request came
    in on (so a self-hosted instance without the variable prints its own host,
    not somebody else's), and only without a request ``http://localhost:8000``.
    """
    configured = (os.getenv("LEAGUELEDGER_BASE_URL") or "").strip().rstrip("/")
    if configured:
        return configured
    if request is not None:
        return str(request.base_url).rstrip("/")
    return "http://localhost:8000"


def _origin_of(url: str) -> Optional[str]:
    parts = urlsplit(url.strip())
    if not parts.scheme or not parts.netloc:
        return None
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}"


def get_allowed_origins() -> List[str]:
    """Origins that may make credentialed cross-origin / state-changing requests."""
    origins: List[str] = []
    base_origin = _origin_of(get_base_url())
    if base_origin:
        origins.append(base_origin)
    for raw in os.getenv("CORS_ALLOWED_ORIGINS", "").split(","):
        raw = raw.strip()
        if not raw:
            continue
        if raw == "*":
            # A wildcard combined with credentials reflects any origin. Never allow it.
            logger.warning("Ignoring '*' in CORS_ALLOWED_ORIGINS; list explicit origins instead.")
            continue
        origin = _origin_of(raw)
        if origin and origin not in origins:
            origins.append(origin)
    return origins


def session_cookie_secure() -> bool:
    value = os.getenv("SESSION_COOKIE_SECURE")
    if value is not None:
        return value.strip().lower() in ("1", "true", "yes", "on")
    return get_base_url().lower().startswith("https://")


def safe_next_url(value: Optional[str], default: str = "/dashboard") -> str:
    """Allow only same-site relative paths as redirect targets.

    Rejects absolute URLs, scheme-relative URLs (``//evil``), backslash tricks
    (``/\\evil`` which browsers normalise to ``//evil``) and control characters.
    """
    if not value:
        return default
    value = value.strip()
    if not value.startswith("/") or value.startswith("//"):
        return default
    if "\\" in value or any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return default
    parts = urlsplit(value)
    if parts.scheme or parts.netloc:
        return default
    return value


def sign_value(secret_key: str, purpose: str, value: str) -> str:
    """Deterministic HMAC-SHA256 signature (hex) bound to a purpose string."""
    message = f"{purpose}:{value}".encode()
    return hmac.new(secret_key.encode(), message, hashlib.sha256).hexdigest()


def verify_signature(secret_key: str, purpose: str, value: str, signature: str) -> bool:
    expected = sign_value(secret_key, purpose, value)
    return hmac.compare_digest(expected, signature or "")
