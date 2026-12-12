#!/usr/bin/env python3
"""API keys for the public API v1 (#177).

A key looks like ``ll_<prefix>_<secret>``: ``prefix`` (8 hex characters) finds
the row, the whole key is compared by its SHA-256 hash in constant time. Only
the hash is stored; the key is shown once when it is created.

Every key belongs to exactly one league and acts with the rights its creator
has in that league *at the moment of the call* (``app.quiz_results``): admins,
quizmasters with a grant for the league (or one venue of it) and publicans of a
venue. A creator who loses that role, or whose account is deactivated, leaves a
key that no longer authenticates. Nothing a key does can reach another league.

Scopes:

* ``read`` - authenticated reads (higher rate limit, key info at ``/api/v1/me``).
* ``nights:write`` - plan quiz nights at venues the creator may enter results for.
* ``cards:write`` - create the winner cards (QR set) of a night the creator may print cards for.
"""
from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Iterable, List, Optional

from sqlalchemy.orm import Session

from .models import ApiKey, Event, League, User
from .quiz_results import can_enter_results, quizmaster_scopes

KEY_PREFIX = "ll_"
SCOPE_READ = "read"
SCOPE_NIGHTS_WRITE = "nights:write"
SCOPE_CARDS_WRITE = "cards:write"
SCOPES = (SCOPE_READ, SCOPE_NIGHTS_WRITE, SCOPE_CARDS_WRITE)

NAME_MAX = 80
MAX_ACTIVE_KEYS_PER_USER_AND_LEAGUE = 10
LAST_USED_RESOLUTION = timedelta(minutes=5)  # don't write the row on every call


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def hash_key(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def clean_scopes(values: Iterable[str]) -> List[str]:
    """Known scopes in canonical order; ``read`` is always included."""
    wanted = {value.strip() for value in values if value}
    return [scope for scope in SCOPES if scope in wanted or scope == SCOPE_READ]


def parse_key(raw: Optional[str]) -> Optional[tuple]:
    """``(prefix, raw)`` for a well-formed key, else None."""
    if not raw or not raw.startswith(KEY_PREFIX) or len(raw) > 200:
        return None
    rest = raw[len(KEY_PREFIX):]
    prefix, sep, secret = rest.partition("_")
    if not sep or len(prefix) != 8 or not secret:
        return None
    return prefix, raw


def bearer_token(authorization: Optional[str]) -> Optional[str]:
    if not authorization:
        return None
    scheme, _, token = authorization.strip().partition(" ")
    if scheme.lower() != "bearer":
        return None
    return token.strip() or None


def can_manage_keys(db: Session, user: Optional[User], league_id: int) -> bool:
    """Who may create keys for a league: whoever has a quizmaster scope there."""
    if user is None or not user.is_active:
        return False
    return any(scope.league.id == league_id for scope in quizmaster_scopes(db, user))


class CreatedKey:
    def __init__(self, row: ApiKey, raw: str):
        self.row = row
        self.raw = raw


class ApiKeyError(ValueError):
    pass


def active_keys_query(db: Session, league_id: int, user_id: Optional[int] = None):
    query = db.query(ApiKey).filter(ApiKey.league_id == league_id, ApiKey.revoked_at.is_(None))
    if user_id is not None:
        query = query.filter(ApiKey.user_id == user_id)
    return query


def create_key(db: Session, user: User, league: League, name: str, scopes: Iterable[str],
               expires_in_days: Optional[int] = None) -> CreatedKey:
    """Create a key (caller commits). Raises ``ApiKeyError`` with a short code."""
    name = " ".join((name or "").split())[:NAME_MAX]
    if not name:
        raise ApiKeyError("missing_name")
    if not can_manage_keys(db, user, league.id):
        raise ApiKeyError("not_allowed")
    now = utcnow()
    active = [key for key in active_keys_query(db, league.id, user.id).all() if not _expired(key, now)]
    if len(active) >= MAX_ACTIVE_KEYS_PER_USER_AND_LEAGUE:
        raise ApiKeyError("too_many")
    if expires_in_days is not None and not 1 <= expires_in_days <= 3650:
        raise ApiKeyError("invalid_expiry")
    while True:
        prefix = secrets.token_hex(4)
        if db.query(ApiKey.id).filter(ApiKey.prefix == prefix).first() is None:
            break
    raw = f"{KEY_PREFIX}{prefix}_{secrets.token_urlsafe(32)}"
    row = ApiKey(
        league_id=league.id,
        user_id=user.id,
        name=name,
        prefix=prefix,
        key_hash=hash_key(raw),
        scopes=clean_scopes(scopes),
        created_at=now,
        expires_at=(now + timedelta(days=expires_in_days)) if expires_in_days else None,
    )
    db.add(row)
    db.flush()
    return CreatedKey(row, raw)


def can_revoke(db: Session, user: Optional[User], key: ApiKey) -> bool:
    if user is None:
        return False
    return key.user_id == user.id or bool(user.is_admin)


def revoke_key(key: ApiKey) -> None:
    if key.revoked_at is None:
        key.revoked_at = utcnow()


def _expired(key: ApiKey, now: datetime) -> bool:
    return key.expires_at is not None and key.expires_at <= now


def authenticate(db: Session, raw_token: Optional[str]) -> Optional[ApiKey]:
    """The live key for ``raw_token``, or None (unknown, revoked, expired, creator without rights).

    Touches ``last_used_at`` at most every few minutes (caller commits).
    """
    parsed = parse_key(raw_token)
    if parsed is None:
        return None
    prefix, raw = parsed
    key = db.query(ApiKey).filter(ApiKey.prefix == prefix).first()
    if key is None or not secrets.compare_digest(key.key_hash, hash_key(raw)):
        return None
    now = utcnow()
    if key.revoked_at is not None or _expired(key, now):
        return None
    creator = key.user
    league = key.league
    if creator is None or not creator.is_active or league is None or not league.is_active:
        return None
    if not can_manage_keys(db, creator, key.league_id):
        return None
    if key.last_used_at is None or now - key.last_used_at >= LAST_USED_RESOLUTION:
        key.last_used_at = now
    return key


def has_scope(key: ApiKey, scope: str) -> bool:
    return scope in (key.scopes or [])


def key_allows(db: Session, key: ApiKey, scope: str, venue: Optional[str] = None,
               event: Optional[Event] = None) -> bool:
    """Whether ``key`` may do ``scope`` in its league (at ``venue`` / on ``event``).

    The creator's current rights decide, never the key alone.
    """
    if not has_scope(key, scope):
        return False
    if event is not None and event.league_id != key.league_id:
        return False
    creator = key.user
    if scope == SCOPE_READ:
        return True
    if scope == SCOPE_NIGHTS_WRITE:
        return can_enter_results(db, creator, key.league_id, venue or "")
    if scope == SCOPE_CARDS_WRITE:
        from .winner_cards import can_print_winner_cards

        return event is not None and can_print_winner_cards(db, creator, event)
    return False
