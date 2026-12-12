"""Opt-in Web Push notifications (#181).

Off unless all three variables are set:

* ``VAPID_PUBLIC_KEY``  - application server key, base64url (uncompressed P-256 point),
* ``VAPID_PRIVATE_KEY`` - the matching private key: base64url (raw or DER) or a path to a PEM file,
* ``VAPID_SUBJECT``     - contact for the push services, ``mailto:...`` or ``https://...``.

Generate a pair once, e.g. ``vapid --gen`` (py-vapid, installed with pywebpush)
or ``npx web-push generate-vapid-keys``. Changing the keys invalidates every
existing subscription: browsers have to subscribe again.

A user switches push on per device (profile page); the browser's subscription
is stored in ``push_subscriptions``. Today one event sends pushes: a quiz night
gets published (quizmaster form or result webhook). Recipients are the members
of the teams with a result that night and the players on its player list who
have push switched on. Subscriptions the push service reports as gone
(HTTP 404/410) are deleted.

Sending happens in a daemon thread after the request committed, so a slow push
service never delays the quizmaster's save. Each replica only sends for the
requests it handled itself; nothing is sent twice for one publish.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
from datetime import datetime, timezone
from typing import Iterable, Optional

from sqlalchemy.orm import Session

from .i18n import DEFAULT_LANGUAGE, translate, user_language
from .models import Event, EventPlayer, EventResult, PushSubscription, TeamMembership, User

logger = logging.getLogger(__name__)

MAX_ENDPOINT_LENGTH = 2000
PUSH_TTL_SECONDS = 12 * 3600
ALLOWED_ENDPOINT_SCHEME = "https://"


def _env(name: str) -> str:
    return (os.getenv(name) or "").strip()


def push_enabled() -> bool:
    return bool(_env("VAPID_PUBLIC_KEY") and _env("VAPID_PRIVATE_KEY") and _env("VAPID_SUBJECT"))


def public_key() -> Optional[str]:
    return _env("VAPID_PUBLIC_KEY") if push_enabled() else None


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def endpoint_hash(endpoint: str) -> str:
    return hashlib.sha256(endpoint.encode("utf-8")).hexdigest()


class InvalidSubscription(ValueError):
    pass


def _clean_subscription(data) -> tuple[str, str, str]:
    if not isinstance(data, dict):
        raise InvalidSubscription("subscription")
    endpoint = data.get("endpoint")
    keys = data.get("keys") or {}
    p256dh = keys.get("p256dh") if isinstance(keys, dict) else None
    auth = keys.get("auth") if isinstance(keys, dict) else None
    if not isinstance(endpoint, str) or not endpoint.startswith(ALLOWED_ENDPOINT_SCHEME):
        raise InvalidSubscription("endpoint")
    if len(endpoint) > MAX_ENDPOINT_LENGTH:
        raise InvalidSubscription("endpoint")
    if not isinstance(p256dh, str) or not 20 <= len(p256dh) <= 200:
        raise InvalidSubscription("p256dh")
    if not isinstance(auth, str) or not 8 <= len(auth) <= 100:
        raise InvalidSubscription("auth")
    return endpoint, p256dh, auth


def save_subscription(db: Session, user: User, data) -> PushSubscription:
    """Store (or move to ``user``) the browser subscription. Caller commits."""
    endpoint, p256dh, auth = _clean_subscription(data)
    digest = endpoint_hash(endpoint)
    row = db.query(PushSubscription).filter(PushSubscription.endpoint_hash == digest).first()
    if row is None:
        row = PushSubscription(endpoint=endpoint, endpoint_hash=digest, created_at=_now())
        db.add(row)
    # Same browser, other account (shared device): the subscription follows the login.
    row.user_id = user.id
    row.p256dh = p256dh
    row.auth = auth
    return row


def delete_subscription(db: Session, user: User, endpoint) -> int:
    if not isinstance(endpoint, str) or not endpoint:
        return 0
    return (db.query(PushSubscription)
            .filter(PushSubscription.endpoint_hash == endpoint_hash(endpoint), PushSubscription.user_id == user.id)
            .delete(synchronize_session=False))


def delete_user_subscriptions(db: Session, user_id: int) -> None:
    """Account deletion: forget every device of the user."""
    db.query(PushSubscription).filter(PushSubscription.user_id == user_id).delete(synchronize_session=False)


def user_has_subscription(db: Session, user_id: int) -> bool:
    return db.query(PushSubscription.id).filter(PushSubscription.user_id == user_id).first() is not None


# --------------------------------------------------------------------------- #
# Sending
# --------------------------------------------------------------------------- #

def _webpush(subscription: PushSubscription, payload: str) -> None:
    """One push message (pywebpush, imported lazily: only needed when push is on)."""
    from pywebpush import webpush

    webpush(
        subscription_info={"endpoint": subscription.endpoint,
                           "keys": {"p256dh": subscription.p256dh, "auth": subscription.auth}},
        data=payload,
        vapid_private_key=_env("VAPID_PRIVATE_KEY"),
        vapid_claims={"sub": _env("VAPID_SUBJECT")},
        ttl=PUSH_TTL_SECONDS,
        timeout=10,
    )


def _gone(exc: Exception) -> bool:
    response = getattr(exc, "response", None)
    return getattr(response, "status_code", None) in (404, 410)


def send_to_users(db: Session, user_ids: Iterable[int], message, sender=None) -> int:
    """Push ``message(user) -> dict`` to every subscription of ``user_ids``. Returns sent count.

    Dead subscriptions are deleted; other errors are logged (without the
    endpoint, which identifies the device) and skipped.
    """
    if not push_enabled():
        return 0
    ids = sorted(set(user_ids))
    if not ids:
        return 0
    sender = sender or _webpush
    sent = 0
    rows = (db.query(PushSubscription, User).join(User, User.id == PushSubscription.user_id)
            .filter(PushSubscription.user_id.in_(ids), User.is_active.isnot(False)).all())
    for subscription, user in rows:
        payload = json.dumps(message(user), ensure_ascii=False)
        try:
            sender(subscription, payload)
        except Exception as exc:  # pywebpush.WebPushException, network errors
            if _gone(exc):
                db.delete(subscription)
            else:
                logger.warning("Push to subscription %s of user %s failed: %s",
                               subscription.id, subscription.user_id, type(exc).__name__)
            continue
        subscription.last_success_at = _now()
        sent += 1
    db.commit()
    return sent


def night_recipients(db: Session, event: Event) -> set[int]:
    """Members of the teams with a result that night plus the players on its list."""
    team_ids = [team_id for (team_id,) in db.query(EventResult.team_id).filter(EventResult.event_id == event.id)]
    users = set()
    if team_ids:
        users |= {uid for (uid,) in db.query(TeamMembership.user_id).filter(TeamMembership.team_id.in_(team_ids))}
    users |= {uid for (uid,) in db.query(EventPlayer.user_id)
              .filter(EventPlayer.event_id == event.id, EventPlayer.user_id.isnot(None))}
    users.discard(None)
    return users


def night_message(event: Event):
    def build(user: User) -> dict:
        lang = user_language(user) or DEFAULT_LANGUAGE
        name = event.name or translate("Quiz night", lang)
        when = event.event_date.strftime("%d.%m.%Y") if event.event_date else ""
        return {
            "title": translate("Results are online", lang),
            "body": translate("%(name)s on %(date)s: see where your team finished.", lang)
            % {"name": name, "date": when},
            "url": f"/leaderboard/nights/{event.id}",
            "tag": f"night-{event.id}",
        }
    return build


def notify_night_published(event_id: int, session_factory=None, sender=None) -> int:
    """Push "results are online" for a just-published night. Own DB session."""
    if not push_enabled():
        return 0
    if session_factory is None:
        from .db import SessionLocal as session_factory
    db = session_factory()
    try:
        event = db.get(Event, event_id)
        if event is None:
            return 0
        return send_to_users(db, night_recipients(db, event), night_message(event), sender=sender)
    except Exception:
        logger.exception("Push for night %s failed", event_id)
        db.rollback()
        return 0
    finally:
        db.close()


def schedule_night_published(event_id: Optional[int]) -> bool:
    """Send the night push in the background (after the caller committed)."""
    if not push_enabled() or event_id is None:
        return False
    threading.Thread(target=notify_night_published, args=(event_id,), name=f"push-night-{event_id}",
                     daemon=True).start()
    return True
