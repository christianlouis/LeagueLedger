"""Personal API tokens and rate limits for the public API v1 and the MCP server (#177, #178).

A token looks like ``llp_<43 url-safe characters>`` (256 bits). It is shown
once when it is created; the database keeps only its SHA-256 hash, a short
prefix for the settings page, its name, its scopes, an optional league and
``last_used_at``.

What a token may do is the intersection of three things:

* its scopes: ``read`` (everything) or ``read,write`` (also the write calls),
* its optional league: a pinned token sees and touches nothing else,
* its user's roles (admin, quizmaster, publican per league and venue): the
  same permission checks as the web pages (``app.quiz_results`` and friends).

Requests without a token see exactly what the website shows anonymously.
A request *with* an unknown, revoked or expired token is refused (401), it
never falls back to anonymous access.

Rate limits are fixed one-minute windows counted in the database
(``api_rate_limits``), so both replicas share one counter per client:
``API_RATE_LIMIT_ANONYMOUS`` (per client IP, default 60/min) and
``API_RATE_LIMIT_TOKEN`` (per token, default 120/min).
"""
from __future__ import annotations

import hashlib
import logging
import os
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional, Tuple

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .models import ApiRateLimit, ApiToken, League, User

logger = logging.getLogger(__name__)

TOKEN_PREFIX = "llp_"
DISPLAY_PREFIX_LENGTH = 12  # "llp_" + 8 characters
NAME_MAX = 100
MAX_TOKENS_PER_USER = 20
SCOPE_READ = "read"
SCOPE_WRITE = "write"
SCOPE_CHOICES = {"read": (SCOPE_READ,), "write": (SCOPE_READ, SCOPE_WRITE)}
LAST_USED_RESOLUTION = timedelta(minutes=1)  # do not write last_used_at on every request

RATE_WINDOW_SECONDS = 60
DEFAULT_ANONYMOUS_LIMIT = 60
DEFAULT_TOKEN_LIMIT = 120


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class ApiTokenError(ValueError):
    """Creating a token failed; ``str(exc)`` is a short error code."""


@dataclass
class Principal:
    """Who is calling: a token with its user, or nobody (anonymous)."""
    user: Optional[User] = None
    token: Optional[ApiToken] = None

    @property
    def authenticated(self) -> bool:
        return self.user is not None

    @property
    def scopes(self) -> frozenset:
        if self.token is None:
            return frozenset()
        return frozenset(part.strip() for part in (self.token.scopes or "").split(",") if part.strip())

    @property
    def can_write(self) -> bool:
        return self.authenticated and SCOPE_WRITE in self.scopes

    @property
    def league_id(self) -> Optional[int]:
        return self.token.league_id if self.token is not None else None

    def allows_league(self, league_id: Optional[int]) -> bool:
        return self.league_id is None or self.league_id == league_id

    def rate_bucket(self, client_ip: str) -> str:
        if self.token is not None:
            return f"token:{self.token.id}"
        return f"ip:{client_ip}"[:100]

    def rate_limit(self) -> int:
        if self.token is not None:
            return _env_int("API_RATE_LIMIT_TOKEN", DEFAULT_TOKEN_LIMIT)
        return _env_int("API_RATE_LIMIT_ANONYMOUS", DEFAULT_ANONYMOUS_LIMIT)


ANONYMOUS = Principal()


class AuthError(Exception):
    """The request carried credentials that are not valid (401)."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _env_int(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, "") or default)
    except ValueError:
        return default
    return max(1, value)


# --------------------------------------------------------------------------- #
# Creating, listing, revoking
# --------------------------------------------------------------------------- #

def new_token_value() -> str:
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def create_token(db: Session, user: User, name: str, scope: str = "read",
                 league_id: Optional[int] = None, expires_in_days: Optional[int] = None) -> Tuple[ApiToken, str]:
    """Create a token for ``user`` (caller commits). Returns the row and the plain token (show once)."""
    name = " ".join((name or "").split())[:NAME_MAX]
    if not name:
        raise ApiTokenError("missing_name")
    if scope not in SCOPE_CHOICES:
        raise ApiTokenError("invalid_scope")
    if league_id is not None:
        league = db.get(League, league_id)
        if league is None or not league.is_active:
            raise ApiTokenError("invalid_league")
    active = db.query(ApiToken).filter(ApiToken.user_id == user.id, ApiToken.revoked_at.is_(None)).count()
    if active >= MAX_TOKENS_PER_USER:
        raise ApiTokenError("too_many_tokens")
    expires_at = None
    if expires_in_days:
        if not 1 <= int(expires_in_days) <= 3660:
            raise ApiTokenError("invalid_expiry")
        expires_at = utcnow() + timedelta(days=int(expires_in_days))
    value = new_token_value()
    token = ApiToken(
        user_id=user.id,
        name=name,
        token_hash=hash_token(value),
        token_prefix=value[:DISPLAY_PREFIX_LENGTH],
        scopes=",".join(SCOPE_CHOICES[scope]),
        league_id=league_id,
        expires_at=expires_at,
    )
    db.add(token)
    db.flush()
    return token, value


def user_tokens(db: Session, user: User):
    return (db.query(ApiToken).filter(ApiToken.user_id == user.id)
            .order_by(ApiToken.revoked_at.isnot(None), ApiToken.created_at.desc(), ApiToken.id.desc()).all())


def revoke_token(db: Session, user: User, token_id: int) -> bool:
    """Revoke one of ``user``'s own tokens (caller commits); False if it is not theirs."""
    token = db.get(ApiToken, token_id)
    if token is None or token.user_id != user.id:
        return False
    if token.revoked_at is None:
        token.revoked_at = utcnow()
    return True


def token_state(token: ApiToken, now: Optional[datetime] = None) -> str:
    now = now or utcnow()
    if token.revoked_at is not None:
        return "revoked"
    if token.expires_at is not None and token.expires_at <= now:
        return "expired"
    return "active"


# --------------------------------------------------------------------------- #
# Authentication
# --------------------------------------------------------------------------- #

def bearer_value(authorization: Optional[str]) -> Optional[str]:
    """The token from an ``Authorization: Bearer ...`` header; ``""`` for a malformed header."""
    if not authorization:
        return None
    scheme, _, value = authorization.strip().partition(" ")
    if scheme.lower() != "bearer" or not value.strip():
        return ""
    return value.strip()


def authenticate(db: Session, authorization: Optional[str], now: Optional[datetime] = None) -> Principal:
    """The caller behind an ``Authorization`` header.

    No header: anonymous. A header that is not a valid, active token of an
    active user: ``AuthError`` (never anonymous, so a typo does not silently
    lose rights or hide a leaked, revoked token being tried).
    """
    value = bearer_value(authorization)
    if value is None:
        return ANONYMOUS
    if not value.startswith(TOKEN_PREFIX) or len(value) > 200:
        raise AuthError("invalid_token")
    token = db.query(ApiToken).filter(ApiToken.token_hash == hash_token(value)).first()
    if token is None:
        raise AuthError("invalid_token")
    now = now or utcnow()
    state = token_state(token, now)
    if state != "active":
        raise AuthError(f"token_{state}")
    user = token.user
    if user is None or user.is_active is False:
        raise AuthError("user_inactive")
    if token.league_id is not None and (token.league is None or not token.league.is_active):
        raise AuthError("league_inactive")
    if token.last_used_at is None or now - token.last_used_at >= LAST_USED_RESOLUTION:
        token.last_used_at = now
        db.commit()
    return Principal(user=user, token=token)


# --------------------------------------------------------------------------- #
# Rate limiting (fixed window in the database, shared by all replicas)
# --------------------------------------------------------------------------- #

@dataclass
class RateResult:
    allowed: bool
    limit: int
    remaining: int
    reset_seconds: int

    def headers(self) -> dict:
        headers = {
            "X-RateLimit-Limit": str(self.limit),
            "X-RateLimit-Remaining": str(max(0, self.remaining)),
            "X-RateLimit-Reset": str(self.reset_seconds),
        }
        if not self.allowed:
            headers["Retry-After"] = str(self.reset_seconds)
        return headers


def _window_start(now: datetime) -> datetime:
    return now.replace(second=0, microsecond=0)


def hit(db: Session, bucket: str, limit: int, now: Optional[datetime] = None) -> RateResult:
    """Count one request for ``bucket`` in the current minute (commits).

    A conditional ``UPDATE count = count + 1`` is atomic on every database, so
    two replicas counting the same client never lose a hit. The first request
    of a window inserts the row; if another pod inserted it a moment earlier,
    the unique key makes us fall back to the update.
    """
    now = now or utcnow()
    window = _window_start(now)
    reset = max(1, RATE_WINDOW_SECONDS - int((now - window).total_seconds()))
    query = db.query(ApiRateLimit).filter(ApiRateLimit.bucket == bucket, ApiRateLimit.window_start == window)
    updated = query.update({ApiRateLimit.count: ApiRateLimit.count + 1}, synchronize_session=False)
    if not updated:
        try:
            with db.begin_nested():
                db.add(ApiRateLimit(bucket=bucket, window_start=window, count=1))
                db.flush()
        except IntegrityError:
            query.update({ApiRateLimit.count: ApiRateLimit.count + 1}, synchronize_session=False)
        else:
            # A new window started: drop windows that ended long ago (any bucket).
            db.query(ApiRateLimit).filter(ApiRateLimit.window_start < window - timedelta(minutes=10)).delete(
                synchronize_session=False)
    db.commit()
    count = db.query(ApiRateLimit.count).filter(ApiRateLimit.bucket == bucket,
                                                ApiRateLimit.window_start == window).scalar() or 0
    return RateResult(allowed=count <= limit, limit=limit, remaining=limit - count, reset_seconds=reset)
