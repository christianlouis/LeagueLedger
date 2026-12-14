"""Web Push notifications, opt-in per device (#279).

Two kinds of messages:

* **Results are out** - after a quiz night is published, every player on that
  night's player list whose team has a result gets one push per device (same
  audience as the night mail, but its own opt-in). Sent by the night-mail
  CronJob (``python -m app.night_mail`` calls :func:`run_night_push`), at most
  once per (user, night) thanks to ``PushDelivery``, never for nights older
  than ``PUSH_MAX_AGE_DAYS`` (default 2) and not during the quiet hours
  (23:00-08:00 Europe/Berlin; the job sends them in the morning).
* **Join request** - the captains of a team get a push right away when
  somebody asks to join (winner card or team page).

Every message also goes to the native app (app/mobile.py, Expo push).

Web Push is switched off unless ``VAPID_PUBLIC_KEY`` and ``VAPID_PRIVATE_KEY`` are set
(``python -m app.push --generate-keys`` prints a fresh pair). ``VAPID_SUBJECT``
is the contact the push services see (default ``mailto:`` + ``ADMIN_EMAIL``).

Privacy: only the push endpoint, the two browser keys and a shortened user
agent are stored. A subscription is deleted when the user switches push off,
deletes the account, or the push service reports it gone (404/410).
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import logging
import os
import re
import sys
from datetime import datetime, time, timedelta, timezone
from typing import Iterable, List, Optional
from urllib.parse import urlsplit

from sqlalchemy import exists, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .i18n import DEFAULT_LANGUAGE, translate, user_language
from .models import Event, EventPlayer, League, MobileDevice, PushDelivery, PushSubscription, User

logger = logging.getLogger(__name__)

MAX_SUBSCRIPTIONS_PER_USER = 10
MAX_ENDPOINT_LENGTH = 1000
TTL_SECONDS = 12 * 3600
QUIET_START = time(23, 0)
QUIET_END = time(8, 0)
# Push services we send to. Anything else is refused, so a forged subscription
# cannot turn the server into a request proxy (SSRF).
ALLOWED_PUSH_HOSTS = re.compile(
    r"(^|\.)("
    r"fcm\.googleapis\.com|android\.googleapis\.com|"
    r"push\.services\.mozilla\.com|"
    r"push\.apple\.com|"
    r"notify\.windows\.com"
    r")$",
    re.IGNORECASE,
)
_B64URL = re.compile(r"^[A-Za-z0-9_-]+={0,2}$")


# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #

def public_key() -> str:
    return (os.getenv("VAPID_PUBLIC_KEY") or "").strip()


def private_key() -> str:
    return (os.getenv("VAPID_PRIVATE_KEY") or "").strip()


def subject() -> str:
    value = (os.getenv("VAPID_SUBJECT") or "").strip()
    if value:
        return value
    admin = (os.getenv("ADMIN_EMAIL") or "").strip()
    return f"mailto:{admin}" if admin else "https://app.leagueledger.net"


def enabled() -> bool:
    return bool(public_key() and private_key())


def max_age_days() -> int:
    try:
        return max(0, int(os.getenv("PUSH_MAX_AGE_DAYS", "2")))
    except ValueError:
        return 2


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def endpoint_hash(endpoint: str) -> str:
    return hashlib.sha256(endpoint.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- #
# Subscriptions
# --------------------------------------------------------------------------- #

class InvalidSubscription(ValueError):
    pass


def _key(value, min_len: int, max_len: int) -> str:
    if not isinstance(value, str) or not _B64URL.match(value) or not min_len <= len(value) <= max_len:
        raise InvalidSubscription("bad key")
    return value


def parse_subscription(data) -> tuple:
    """``(endpoint, p256dh, auth)`` from the browser's PushSubscription JSON, validated."""
    if not isinstance(data, dict):
        raise InvalidSubscription("not an object")
    endpoint = data.get("endpoint")
    if not isinstance(endpoint, str) or len(endpoint) > MAX_ENDPOINT_LENGTH:
        raise InvalidSubscription("bad endpoint")
    parts = urlsplit(endpoint)
    if parts.scheme != "https" or not parts.hostname or parts.port not in (None, 443) or parts.username \
            or not ALLOWED_PUSH_HOSTS.search(parts.hostname):
        raise InvalidSubscription("push service not allowed")
    keys = data.get("keys")
    if not isinstance(keys, dict):
        raise InvalidSubscription("no keys")
    # p256dh: 65-byte uncompressed P-256 point (87 chars base64url); auth: 16 bytes (22 chars).
    return endpoint, _key(keys.get("p256dh"), 80, 100), _key(keys.get("auth"), 16, 30)


def save_subscription(db: Session, user: User, data, user_agent: Optional[str] = None) -> PushSubscription:
    endpoint, p256dh, auth = parse_subscription(data)
    digest = endpoint_hash(endpoint)
    row = db.query(PushSubscription).filter(PushSubscription.endpoint_hash == digest).first()
    if row is None:
        count = db.query(PushSubscription).filter(PushSubscription.user_id == user.id).count()
        if count >= MAX_SUBSCRIPTIONS_PER_USER:
            oldest = (db.query(PushSubscription).filter(PushSubscription.user_id == user.id)
                      .order_by(PushSubscription.created_at, PushSubscription.id).first())
            db.delete(oldest)
        row = PushSubscription(endpoint=endpoint, endpoint_hash=digest)
        db.add(row)
    # The same browser after a logout/login belongs to whoever is signed in now.
    row.user_id = user.id
    row.p256dh = p256dh
    row.auth = auth
    row.failures = 0
    row.user_agent = (user_agent or "")[:200] or None
    try:
        db.commit()
    except IntegrityError:  # the same browser subscribed twice at once
        db.rollback()
        row = db.query(PushSubscription).filter(PushSubscription.endpoint_hash == digest).one()
    return row


def remove_subscription(db: Session, user: User, endpoint: Optional[str]) -> int:
    query = db.query(PushSubscription).filter(PushSubscription.user_id == user.id)
    if endpoint:
        query = query.filter(PushSubscription.endpoint_hash == endpoint_hash(endpoint))
    removed = query.delete(synchronize_session=False)
    db.commit()
    return removed


def delete_user_push(db: Session, user_id: int) -> None:
    """Account deletion: no device and no delivery record stays behind."""
    from . import mobile

    db.query(PushSubscription).filter(PushSubscription.user_id == user_id).delete(synchronize_session=False)
    db.query(PushDelivery).filter(PushDelivery.user_id == user_id).delete(synchronize_session=False)
    mobile.delete_user(db, user_id)


def any_enabled() -> bool:
    """Web Push or the native app's push (app/mobile.py) can deliver."""
    from . import mobile

    return enabled() or mobile.push_enabled()


def has_subscription(db: Session, user_id: int) -> bool:
    return db.query(PushSubscription.id).filter(PushSubscription.user_id == user_id).first() is not None


# --------------------------------------------------------------------------- #
# Sending
# --------------------------------------------------------------------------- #

def _webpush(subscription: PushSubscription, payload: str) -> int:
    """Send one message. Returns the push service's HTTP status (0 on network errors)."""
    from pywebpush import WebPushException, webpush

    try:
        response = webpush(
            subscription_info={"endpoint": subscription.endpoint,
                               "keys": {"p256dh": subscription.p256dh, "auth": subscription.auth}},
            data=payload,
            vapid_private_key=private_key(),
            vapid_claims={"sub": subject()},
            ttl=TTL_SECONDS,
            timeout=10,
        )
        return getattr(response, "status_code", 201) or 201
    except WebPushException as exc:
        status = getattr(getattr(exc, "response", None), "status_code", 0) or 0
        logger.info("Push to %s failed: %s", urlsplit(subscription.endpoint).hostname, status or exc)
        return status
    except Exception:  # network trouble must never break the caller
        logger.exception("Push to %s failed", urlsplit(subscription.endpoint).hostname)
        return 0


SEND = _webpush  # tests replace this


def send_to_user(db: Session, user_id: int, title: str, body: str, url: str, tag: str) -> int:
    """Send to every device of ``user_id`` (browsers and the native app). Returns how many accepted it."""
    if not url.startswith("/") or url.startswith("//"):
        url = "/"
    from . import mobile

    delivered = mobile.send(db, user_id, title, body, url, tag)
    if not enabled():
        return delivered
    payload = json.dumps({"title": title[:120], "body": body[:240], "url": url, "tag": tag[:64]})
    for subscription in db.query(PushSubscription).filter(PushSubscription.user_id == user_id).all():
        status = SEND(subscription, payload)
        if 200 <= status < 300:
            delivered += 1
            subscription.last_success_at = _utcnow()
            subscription.failures = 0
        elif status in (404, 410):  # the browser dropped the subscription
            db.delete(subscription)
        else:
            subscription.failures = (subscription.failures or 0) + 1
            if subscription.failures >= 5:
                db.delete(subscription)
    db.commit()
    return delivered


def _t(message: str, user: User, **values) -> str:
    text = translate(message, user_language(user) or DEFAULT_LANGUAGE)
    return text % values if values else text


def notify_join_request(db: Session, captains: Iterable[User], requester_name: str, team_name: str,
                        team_id: int) -> int:
    """Captains: somebody wants to join the team (best effort, never raises)."""
    sent = 0
    for captain in captains:
        try:
            sent += send_to_user(
                db, captain.id,
                _t("Join request for %(team)s", captain, team=team_name),
                _t("%(name)s wants to join your team. Open the team page to accept or decline.", captain,
                   name=requester_name),
                f"/teams/{team_id}",
                f"join-{team_id}",
            )
        except Exception:  # pragma: no cover - push must never break the request
            logger.exception("Join request push for team %s failed", team_id)
    return sent


def notify_join_request_later(captain_ids: List[int], requester_name: str, team_name: str, team_id: int) -> None:
    """BackgroundTasks entry: own session, so the request is answered before the push goes out."""
    if not any_enabled() or not captain_ids:
        return
    from .db import SessionLocal

    db = SessionLocal()
    try:
        captains = db.query(User).filter(User.id.in_(captain_ids)).all()
        notify_join_request(db, captains, requester_name, team_name, team_id)
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# Results are out (run by the night-mail CronJob)
# --------------------------------------------------------------------------- #

def in_quiet_hours(now: datetime) -> bool:
    return now.time() >= QUIET_START or now.time() < QUIET_END


def due_push_events(db: Session, now: datetime) -> List[Event]:
    from .quiz_results import published_only

    first_day = now.date() - timedelta(days=max_age_days())
    return (
        db.query(Event)
        .join(League, League.id == Event.league_id)
        .filter(published_only(), Event.results.any(), League.is_active.isnot(False))
        .filter(Event.event_date >= datetime.combine(first_day, time.min), Event.event_date <= now)
        .order_by(Event.event_date, Event.id)
        .all()
    )


def _claim(db: Session, user_id: int, event_id: int) -> bool:
    try:
        db.add(PushDelivery(user_id=user_id, event_id=event_id))
        db.commit()
        return True
    except IntegrityError:
        db.rollback()
        return False


def run_night_push(db: Session, now: Optional[datetime] = None) -> int:
    """Push "results are out" once per (player, night). ``now`` is local (Europe/Berlin) time."""
    if not any_enabled():
        return 0
    if now is None:
        from .night_mail import localnow
        now = localnow()
    if in_quiet_hours(now):
        return 0
    from .night_report import night_rows

    sent = 0
    for event in due_push_events(db, now):
        rows = {row["team_id"]: row for row in night_rows(event)}
        done = {row.user_id for row in db.query(PushDelivery.user_id).filter(PushDelivery.event_id == event.id)}
        reachable = or_(
            exists().where(PushSubscription.user_id == EventPlayer.user_id),
            exists().where(MobileDevice.user_id == EventPlayer.user_id),
        )
        players = (
            db.query(EventPlayer.user_id, EventPlayer.team_id)
            .filter(EventPlayer.event_id == event.id, EventPlayer.user_id.isnot(None), reachable)
            .distinct()
            .all()
        )
        league_name = event.league.name if event.league else "LeagueLedger"
        for user_id, team_id in players:
            if user_id in done or team_id not in rows:
                continue
            done.add(user_id)
            user = db.get(User, user_id)
            if user is None or not user.is_active or not _claim(db, user_id, event.id):
                continue
            row = rows[team_id]
            sent += send_to_user(
                db, user_id,
                _t("%(league)s: results are out", user, league=league_name),
                _t("%(team)s finished in place %(place)s with %(points)s points.", user,
                   team=row["team"], place=row["placement"], points=row["quiz_points"]),
                f"/leaderboard/nights/{event.id}",
                f"night-{event.id}",
            )
    return sent


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def generate_keys() -> dict:
    """A fresh VAPID key pair: the public key as the browser needs it, the private key as pywebpush takes it."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    raw_private = key.private_numbers().private_value.to_bytes(32, "big")
    raw_public = key.public_key().public_bytes(serialization.Encoding.X962,
                                               serialization.PublicFormat.UncompressedPoint)
    b64 = lambda raw: base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")  # noqa: E731
    return {"VAPID_PUBLIC_KEY": b64(raw_public), "VAPID_PRIVATE_KEY": b64(raw_private)}


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Web Push for LeagueLedger (#279).")
    parser.add_argument("--generate-keys", action="store_true", help="print a new VAPID key pair")
    args = parser.parse_args(argv)
    if args.generate_keys:
        for name, value in generate_keys().items():
            print(f"{name}={value}")
        return 0
    parser.print_help()
    return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
