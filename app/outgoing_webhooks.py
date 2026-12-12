"""Outgoing, HMAC-signed webhooks when a quiz night is published (#231).

A pub configures one HTTPS receiver (``PubWebhook``) on
``/quizmaster/pubs/{id}/webhook``. When a night at the pub's venue is
published (manual form or the inbound results webhook), a delivery row
(``WebhookDelivery``) is written **in the same transaction** (outbox). After
the commit the request tries to send it once; failures are retried with
backoff by ``python -m app.outgoing_webhooks`` (Kubernetes CronJob). Several
replicas or overlapping runs never send a delivery twice at the same time: a
conditional UPDATE claims a row before sending.

Signature: the same scheme as the inbound results webhook
(``app.quiz_results.compute_signature``)::

    X-LeagueLedger-Timestamp: <unix seconds>
    X-LeagueLedger-Signature: sha256=hex(HMAC_SHA256(secret, timestamp + "." + body))

SSRF protection: only ``https://`` URLs; host names under internal suffixes
and IP literals outside the public internet are refused when saving; at send
time the host is resolved and *every* address must be public (no private,
loopback, link-local, CGNAT/cluster, multicast or reserved ranges), and the
connection goes to the checked address (TLS still verifies the host name), so
DNS rebinding cannot redirect it. Redirects are not followed.

Contract: docs/integrations/outgoing-webhooks.md
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import logging
import os
import secrets
import socket
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Callable, List, Optional
from urllib.parse import urlsplit, urlunsplit

from sqlalchemy import or_
from sqlalchemy.orm import Session

from .models import Event, Pub, PubWebhook, WebhookDelivery
from .quiz_results import SIGNATURE_HEADER, STATUS_PUBLISHED, TIMESTAMP_HEADER, compute_signature, is_trial_night
from .security_config import get_secret_key, sign_value

logger = logging.getLogger(__name__)

EVENT_PUBLISHED = "quiz_night.published"
EVENT_UPDATED = "quiz_night.updated"
EVENT_PING = "ping"
EVENT_HEADER = "X-LeagueLedger-Event"
DELIVERY_HEADER = "X-LeagueLedger-Delivery"
USER_AGENT = "LeagueLedger-Webhook/1"

STATUS_PENDING = "pending"
STATUS_DELIVERED = "delivered"
STATUS_FAILED = "failed"

URL_MAX = 500
TIMEOUT_SECONDS = 10
LOCK_SECONDS = 120
# Seconds to wait after the 1st, 2nd, ... failed attempt; after the last one the delivery is given up.
BACKOFF_SECONDS = (60, 300, 900, 3600, 3 * 3600, 6 * 3600, 12 * 3600, 24 * 3600)
MAX_ATTEMPTS = len(BACKOFF_SECONDS) + 1
KEEP_LOG_DAYS = 90
SECRET_PURPOSE = "pub-webhook-secret"
PENDING_KEY = "outgoing_webhook_delivery_ids"
BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".intranet", ".lan", ".home", ".home.arpa", ".corp",
                    ".svc", ".cluster.local")


class WebhookError(ValueError):
    """The receiver URL is not acceptable; ``str(exc)`` is a short code."""


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# --------------------------------------------------------------------------- #
# Secrets
# --------------------------------------------------------------------------- #

def new_salt() -> str:
    return secrets.token_hex(32)


def webhook_secret(hook: PubWebhook) -> str:
    """The signing secret of ``hook``: derived from SECRET_KEY and the stored salt, never stored."""
    return "whsec_" + sign_value(get_secret_key(), SECRET_PURPOSE, f"{hook.id}:{hook.secret_salt}")


# --------------------------------------------------------------------------- #
# URL checks (SSRF)
# --------------------------------------------------------------------------- #

def is_public_ip(value) -> bool:
    ip = ipaddress.ip_address(value)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return bool(ip.is_global and not ip.is_multicast and not ip.is_reserved and not ip.is_private
                and not ip.is_loopback and not ip.is_link_local and not ip.is_unspecified)


def resolve_host(host: str, port: int) -> List[str]:
    """Every address ``host`` resolves to (tests replace this)."""
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(info[4][0] for info in infos))


def _ascii_host(host: str) -> str:
    try:
        return host.encode("idna").decode("ascii").lower()
    except UnicodeError:
        raise WebhookError("invalid_url") from None


def validate_url(url: str) -> str:
    """The normalised receiver URL, or ``WebhookError`` (no DNS lookup)."""
    url = (url or "").strip()
    if not url:
        raise WebhookError("missing_url")
    if len(url) > URL_MAX:
        raise WebhookError("url_too_long")
    parts = urlsplit(url)
    if parts.scheme.lower() != "https":
        raise WebhookError("https_required")
    if parts.username or parts.password:
        raise WebhookError("credentials_in_url")
    try:
        port = parts.port
    except ValueError:
        raise WebhookError("invalid_url") from None
    host = (parts.hostname or "").rstrip(".")
    if not host:
        raise WebhookError("invalid_url")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        if not is_public_ip(ip):
            raise WebhookError("private_address")
        netloc = f"[{ip.compressed}]" if ip.version == 6 else ip.compressed
    else:
        host = _ascii_host(host)
        if "." not in host or host == "localhost" or host.endswith(BLOCKED_SUFFIXES):
            raise WebhookError("private_address")
        netloc = host
    if port and port != 443:
        netloc = f"{netloc}:{port}"
    return urlunsplit(("https", netloc, parts.path or "/", parts.query, ""))


def public_addresses(url: str) -> List[str]:
    """Resolve the receiver; every address must be public, else ``WebhookError``."""
    parts = urlsplit(url)
    host, port = parts.hostname, parts.port or 443
    try:
        addresses = resolve_host(host, port)
    except (OSError, UnicodeError):
        raise WebhookError("unresolvable_host") from None
    if not addresses:
        raise WebhookError("unresolvable_host")
    if not all(is_public_ip(address) for address in addresses):
        raise WebhookError("private_address")
    return addresses


# --------------------------------------------------------------------------- #
# Sending
# --------------------------------------------------------------------------- #

def send_http(url: str, headers: dict, body: bytes, transport=None) -> int:
    """POST ``body`` to the checked address of ``url``; returns the HTTP status.

    Connects to the resolved, verified IP address (no second DNS lookup that a
    rebinding attacker could answer differently) while TLS still checks the
    certificate against the host name (SNI). No redirects, no proxy, the
    response body is not read.
    """
    import httpx

    address = public_addresses(url)[0]
    parts = urlsplit(url)
    host = parts.hostname
    port = parts.port or 443
    ip = ipaddress.ip_address(address)
    target_netloc = f"[{ip.compressed}]:{port}" if ip.version == 6 else f"{ip.compressed}:{port}"
    target = urlunsplit(("https", target_netloc, parts.path or "/", parts.query, ""))
    request_headers = {**headers, "Host": host if port == 443 else f"{host}:{port}"}
    with httpx.Client(timeout=TIMEOUT_SECONDS, follow_redirects=False, trust_env=False,
                      transport=transport) as client:
        with client.stream("POST", target, content=body, headers=request_headers,
                           extensions={"sni_hostname": host}) as response:
            return response.status_code


def base_url() -> str:
    configured = (os.getenv("LEAGUELEDGER_BASE_URL") or os.getenv("APP_BASE_URL") or "").strip().rstrip("/")
    return configured or "https://rover.leagueledger.net"


def signed_headers(hook: PubWebhook, delivery: WebhookDelivery, body: bytes, now: Optional[float] = None) -> dict:
    timestamp = str(int(now if now is not None else time.time()))
    return {
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
        EVENT_HEADER: delivery.event_type,
        DELIVERY_HEADER: delivery.delivery_id,
        TIMESTAMP_HEADER: timestamp,
        SIGNATURE_HEADER: compute_signature(webhook_secret(hook), timestamp, body),
    }


# --------------------------------------------------------------------------- #
# Payloads and the outbox
# --------------------------------------------------------------------------- #

def _envelope(delivery_id: str, event_type: str, pub: Pub, data: dict) -> str:
    body = {
        "id": delivery_id,
        "type": event_type,
        "created_at": utcnow().replace(microsecond=0).isoformat() + "Z",
        "pub": {"name": pub.name, "slug": pub.slug},
        "data": data,
    }
    return json.dumps(body, ensure_ascii=False, separators=(",", ":"))


def night_data(event: Event) -> dict:
    """Public fields of a published night, the same shape as ``GET /api/v1/nights/{id}``."""
    from .public_api import night_json

    night = night_json(event, base_url(), with_results=True)
    league = event.league
    night["league"] = {"slug": league.slug, "name": league.name} if league is not None else None
    return {"night": night}


def receiver_for(db: Session, event: Event) -> Optional[PubWebhook]:
    from .pubs import pub_for_venue

    pub = pub_for_venue(db, event.location)
    if pub is None or not pub.is_active:
        return None
    return db.query(PubWebhook).filter(PubWebhook.pub_id == pub.id, PubWebhook.is_active == True).first()  # noqa: E712


def _queue(db: Session, hook: PubWebhook, event_type: str, data: dict, event: Optional[Event] = None,
           now: Optional[datetime] = None) -> WebhookDelivery:
    delivery_id = str(uuid.uuid4())
    delivery = WebhookDelivery(
        webhook_id=hook.id,
        event_id=event.id if event is not None else None,
        event_type=event_type,
        delivery_id=delivery_id,
        payload=_envelope(delivery_id, event_type, hook.pub, data),
        status=STATUS_PENDING,
        attempts=0,
        next_attempt_at=now or utcnow(),
    )
    db.add(delivery)
    db.flush()
    db.info.setdefault(PENDING_KEY, []).append(delivery.id)
    return delivery


def enqueue_night(db: Session, event: Event, previous_status: Optional[str] = None) -> Optional[WebhookDelivery]:
    """Queue the "night published/updated" delivery for the venue's pub, if it has a receiver (caller commits).

    Never raises: a broken webhook setting must not stop a night from being saved.
    """
    try:
        with db.begin_nested():
            if (event.status not in (STATUS_PUBLISHED, None) or is_trial_night(event) or event.league is None
                    or not event.league.is_active or event.league.pub_group_id):
                return None
            db.flush()
            db.refresh(event, ["results"])
            if not event.results:
                return None
            hook = receiver_for(db, event)
            if hook is None:
                return None
            # ``previous_status`` is None for a night that is new in this transaction.
            event_type = EVENT_UPDATED if previous_status == STATUS_PUBLISHED else EVENT_PUBLISHED
            return _queue(db, hook, event_type, night_data(event), event=event)
    except Exception:
        logger.exception("Could not queue the outgoing webhook for night %s", getattr(event, "id", None))
        return None


def queue_ping(db: Session, hook: PubWebhook) -> WebhookDelivery:
    """A test delivery ("Send test event"), caller commits."""
    return _queue(db, hook, EVENT_PING, {"message": "Test event from LeagueLedger. Your receiver works."})


# --------------------------------------------------------------------------- #
# Delivering
# --------------------------------------------------------------------------- #

def _due(now: datetime):
    return (
        (WebhookDelivery.status == STATUS_PENDING)
        & or_(WebhookDelivery.next_attempt_at.is_(None), WebhookDelivery.next_attempt_at <= now)
        & or_(WebhookDelivery.locked_until.is_(None), WebhookDelivery.locked_until < now)
    )


def claim(db: Session, delivery_id: int, now: datetime) -> bool:
    """Take one due delivery for this process (commits). False if it is not due or someone else has it."""
    claimed = db.query(WebhookDelivery).filter(WebhookDelivery.id == delivery_id, _due(now)).update(
        {
            WebhookDelivery.locked_until: now + timedelta(seconds=LOCK_SECONDS),
            WebhookDelivery.attempts: WebhookDelivery.attempts + 1,
            WebhookDelivery.last_attempt_at: now,
        },
        synchronize_session=False,
    )
    db.commit()
    return claimed == 1


def deliver(db: Session, delivery_id: int, now: Optional[datetime] = None,
            send: Optional[Callable[[str, dict, bytes], int]] = None) -> Optional[WebhookDelivery]:
    """Send one delivery if it is due (commits). Returns the row, or None if it was not claimed."""
    now = now or utcnow()
    if not claim(db, delivery_id, now):
        return None
    delivery = db.get(WebhookDelivery, delivery_id)
    db.refresh(delivery)
    hook = delivery.webhook
    status, error = None, None
    if hook is None or not hook.is_active:
        error = "receiver_disabled"
    else:
        body = delivery.payload.encode("utf-8")
        try:
            url = validate_url(hook.url)
            status = (send or send_http)(url, signed_headers(hook, delivery, body), body)
        except WebhookError as exc:
            error = str(exc)
        except Exception as exc:  # network errors, TLS, timeouts
            error = type(exc).__name__
    delivery.locked_until = None
    delivery.response_status = status
    if status is not None and 200 <= status < 300:
        delivery.status = STATUS_DELIVERED
        delivery.delivered_at = now
        delivery.next_attempt_at = None
        delivery.last_error = None
    else:
        delivery.last_error = (error or f"http_{status}")[:255]
        # A test ping is not retried: the person who sent it sees the result right away.
        if error == "receiver_disabled" or delivery.event_type == EVENT_PING or delivery.attempts >= MAX_ATTEMPTS:
            delivery.status = STATUS_FAILED
            delivery.next_attempt_at = None
        else:
            delivery.next_attempt_at = now + timedelta(seconds=BACKOFF_SECONDS[delivery.attempts - 1])
    db.commit()
    log = logger.info if delivery.status == STATUS_DELIVERED else logger.warning
    log("Webhook delivery %s (%s) to pub %s: %s after attempt %s%s", delivery.delivery_id, delivery.event_type,
        hook.pub_id if hook else "?", delivery.status, delivery.attempts,
        f" ({delivery.last_error})" if delivery.last_error else "")
    return delivery


def deliver_ids(ids: List[int], session_factory=None) -> None:
    """Background task after a commit: try the freshly queued deliveries once."""
    if session_factory is None:
        from .db import SessionLocal as session_factory
    db = session_factory()
    try:
        for delivery_id in ids:
            try:
                deliver(db, delivery_id)
            except Exception:
                db.rollback()
                logger.exception("Webhook delivery %s failed unexpectedly", delivery_id)
    finally:
        db.close()


def after_commit_task(db: Session):
    """A Starlette ``BackgroundTask`` that sends what this session queued, or None."""
    from starlette.background import BackgroundTask

    ids = db.info.pop(PENDING_KEY, [])
    if not ids:
        return None
    from . import db as db_module

    return BackgroundTask(deliver_ids, list(ids), db_module.SessionLocal)


def drain(db: Session, now: Optional[datetime] = None, limit: int = 200,
          send: Optional[Callable[[str, dict, bytes], int]] = None) -> dict:
    """Send every due delivery (oldest first) and prune the old log (commits)."""
    now = now or utcnow()
    ids = [row.id for row in db.query(WebhookDelivery.id).filter(_due(now))
           .order_by(WebhookDelivery.next_attempt_at, WebhookDelivery.id).limit(limit).all()]
    counts = {"due": len(ids), "delivered": 0, "retry": 0, "failed": 0, "skipped": 0}
    for delivery_id in ids:
        delivery = deliver(db, delivery_id, now=now, send=send)
        if delivery is None:
            counts["skipped"] += 1
        elif delivery.status == STATUS_DELIVERED:
            counts["delivered"] += 1
        elif delivery.status == STATUS_FAILED:
            counts["failed"] += 1
        else:
            counts["retry"] += 1
    counts["pruned"] = db.query(WebhookDelivery).filter(
        WebhookDelivery.status.in_((STATUS_DELIVERED, STATUS_FAILED)),
        WebhookDelivery.created_at < now - timedelta(days=KEEP_LOG_DAYS),
    ).delete(synchronize_session=False)
    db.commit()
    return counts


def main(argv=None) -> int:
    """``python -m app.outgoing_webhooks``: send due deliveries (CronJob, e.g. every 5 minutes)."""
    parser = argparse.ArgumentParser(description="Send due outgoing webhooks (#231).")
    parser.add_argument("--limit", type=int, default=200, help="most deliveries per run")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    from .db import SessionLocal

    db = SessionLocal()
    try:
        counts = drain(db, limit=max(1, args.limit))
    finally:
        db.close()
    logger.info("Outgoing webhooks: %s", counts)
    return 0


if __name__ == "__main__":
    sys.exit(main())
