"""Outbound webhooks per pub (#231).

When a quiz night at a pub is published, corrected or taken back,
LeagueLedger POSTs a signed JSON message to every active receiver the pub's
publicans entered (Zapier, Make, n8n, the pub's own website, ...).

* **Outbox:** :func:`notify_night_change` only writes ``WebhookDelivery`` rows
  in the same transaction as the night. A background loop in the web app
  (:func:`deliver_due`, every ``POLL_SECONDS``) sends them; several replicas
  are safe because a sender claims a row with a conditional UPDATE (lease).
* **Signature:** same scheme as the inbound results webhook:
  ``X-LeagueLedger-Signature: sha256=HMAC_SHA256(secret, "<timestamp>.<body>")``.
* **Retries:** non-2xx answers and network errors are retried with backoff
  (``RETRY_DELAYS``); after the last attempt the delivery is ``failed``.
  Receivers deduplicate by ``X-LeagueLedger-Delivery`` (at-least-once).
* **SSRF guard:** only ``https`` URLs whose host resolves to public IP
  addresses only. The connection goes to the checked address (no second DNS
  lookup), redirects are not followed.
* **Privacy:** the body carries what the public night page shows (team
  names, places, points), never player names or e-mail addresses.

Contract: docs/integrations/outbound-webhooks.md.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import logging
import secrets as secrets_module
import socket
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterable, List, Optional, Tuple
from urllib.parse import urlsplit, urlunsplit

import httpx
from sqlalchemy import update
from sqlalchemy.orm import Session

from . import localtime
from .models import Event, League, Pub, PubWebhook, WebhookDelivery
from .quiz_results import compute_signature

logger = logging.getLogger(__name__)

EVENT_PUBLISHED = "night.published"
EVENT_UPDATED = "night.updated"
EVENT_UNPUBLISHED = "night.unpublished"
EVENT_PING = "ping"
EVENT_TYPES = (EVENT_PUBLISHED, EVENT_UPDATED, EVENT_UNPUBLISHED, EVENT_PING)

STATUS_PENDING = "pending"
STATUS_SENT = "sent"
STATUS_FAILED = "failed"

MAX_WEBHOOKS_PER_PUB = 3
URL_MAX = 500
# Wait before attempt 2, 3, ...: 1 min, 5 min, 30 min, 2 h, 6 h, 24 h.
RETRY_DELAYS = (60, 300, 1800, 7200, 21600, 86400)
MAX_ATTEMPTS = len(RETRY_DELAYS) + 1
LEASE_SECONDS = 120
TIMEOUT_SECONDS = 10.0
POLL_SECONDS = 30
BATCH = 50
RETENTION_DAYS = 30
USER_AGENT = "LeagueLedger-Webhooks/1"

TIMESTAMP_HEADER = "X-LeagueLedger-Timestamp"
SIGNATURE_HEADER = "X-LeagueLedger-Signature"
EVENT_HEADER = "X-LeagueLedger-Event"
DELIVERY_HEADER = "X-LeagueLedger-Delivery"


class WebhookUrlError(ValueError):
    """The receiver URL is not allowed; the message is an error code."""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def new_secret() -> str:
    return "whsec_" + secrets_module.token_urlsafe(32)


# --------------------------------------------------------------------------- #
# URL checks (SSRF guard)
# --------------------------------------------------------------------------- #

def _ip_allowed(ip: ipaddress._BaseAddress) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


def normalize_url(raw: str) -> str:
    """Syntax check of a receiver URL; returns it cleaned. Raises WebhookUrlError."""
    value = (raw or "").strip()
    if not value:
        raise WebhookUrlError("missing_url")
    if len(value) > URL_MAX:
        raise WebhookUrlError("url_too_long")
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        raise WebhookUrlError("invalid_url") from None
    if parts.scheme.lower() != "https":
        raise WebhookUrlError("https_only")
    host = (parts.hostname or "").rstrip(".").lower()
    if not host or parts.username or parts.password:
        raise WebhookUrlError("invalid_url")
    if any(ch.isspace() for ch in value):
        raise WebhookUrlError("invalid_url")
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
        if "." not in host or host.endswith((".local", ".internal", ".localhost", ".svc", ".cluster.local")) \
                or host == "localhost":
            raise WebhookUrlError("private_address") from None
    if literal is not None and not _ip_allowed(literal):
        raise WebhookUrlError("private_address")
    netloc = f"[{host}]" if literal is not None and literal.version == 6 else host
    if port is not None and port != 443:
        netloc = f"{netloc}:{port}"
    return urlunsplit(("https", netloc, parts.path or "/", parts.query, ""))


Resolver = Callable[[str, int], List[str]]


def _system_resolver(host: str, port: int) -> List[str]:
    # Trailing dot: an absolute name, never completed with the cluster's search domains.
    infos = socket.getaddrinfo(host.rstrip(".") + ".", port, type=socket.SOCK_STREAM)
    return [info[4][0] for info in infos]


def resolve_public(url: str, resolver: Optional[Resolver] = None) -> Tuple[str, str, int]:
    """Resolve the URL's host; every address must be public. Returns (host, ip, port)."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    port = parts.port or 443
    try:
        addresses = (resolver or _system_resolver)(host, port)
    except (OSError, UnicodeError):
        raise WebhookUrlError("dns_failed") from None
    ips = []
    for address in addresses:
        try:
            ips.append(ipaddress.ip_address(address.split("%", 1)[0]))
        except ValueError:
            raise WebhookUrlError("dns_failed") from None
    if not ips:
        raise WebhookUrlError("dns_failed")
    if not all(_ip_allowed(ip) for ip in ips):
        raise WebhookUrlError("private_address")
    return host, str(ips[0]), port


# --------------------------------------------------------------------------- #
# Message bodies
# --------------------------------------------------------------------------- #

def _base_url() -> str:
    from .utils import mail
    return (mail.APP_BASE_URL or "").rstrip("/")


def _number(value):
    if value is None:
        return None
    value = float(value)
    return int(value) if value.is_integer() else value


def pub_of_night(db: Session, event: Event) -> Optional[Pub]:
    """The pub a night belongs to: by venue name, else the league's pub."""
    from .pubs import pub_for_venue

    pub = pub_for_venue(db, event.location)
    if pub is None and event.league is not None:
        pub = event.league.pub
    return pub


def _pub_json(pub: Pub, base: str) -> dict:
    return {"name": pub.name, "slug": pub.slug, "url": f"{base}/pubs/{pub.slug}"}


def _league_json(league: Optional[League], base: str) -> Optional[dict]:
    if league is None:
        return None
    url = (f"{base}/leagues/{league.slug}" if league.slug and league.is_active
           else f"{base}/leaderboard/?league_id={league.id}")
    return {"name": league.name, "slug": league.slug, "url": url}


def night_payload(db: Session, event: Event, event_type: str, pub: Pub, delivery_id: str,
                  now: Optional[datetime] = None) -> dict:
    from .night_report import night_rows

    base = _base_url()
    night = {
        "id": event.id,
        "name": event.name,
        "date": event.event_date.isoformat() if event.event_date else None,
        "timezone": localtime.zone_name(),
        "venue": event.location,
        "quiz_set": event.quiz_set,
        "quizmaster": event.quizmaster_name,
        "url": f"{base}/leaderboard/nights/{event.id}",
    }
    body = {
        "id": delivery_id,
        "type": event_type,
        "created_at": (now or _utcnow()).replace(microsecond=0).isoformat() + "Z",
        "pub": _pub_json(pub, base),
        "league": _league_json(event.league, base),
        "night": night,
    }
    if event_type == EVENT_UNPUBLISHED:
        body["results"] = []
    else:
        rows = night_rows(event)
        night["teams"] = len(rows)
        body["results"] = [
            {"place": row["placement"], "team": row["team"], "quiz_points": row["quiz_points"],
             "league_points": row["league_points"]}
            for row in rows
        ]
    return body


def ping_payload(pub: Pub, delivery_id: str, now: Optional[datetime] = None) -> dict:
    return {
        "id": delivery_id,
        "type": EVENT_PING,
        "created_at": (now or _utcnow()).replace(microsecond=0).isoformat() + "Z",
        "pub": _pub_json(pub, _base_url()),
        "message": "Test message from LeagueLedger. Your receiver works.",
    }


def _encode(body: dict) -> str:
    return json.dumps(body, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


# --------------------------------------------------------------------------- #
# Enqueue
# --------------------------------------------------------------------------- #

def active_webhooks(db: Session, pub: Optional[Pub]) -> List[PubWebhook]:
    if pub is None or not pub.is_active:
        return []
    return (db.query(PubWebhook)
            .filter(PubWebhook.pub_id == pub.id, PubWebhook.is_active == True)  # noqa: E712
            .order_by(PubWebhook.id).all())


def change_type(was_status: Optional[str], new_status: Optional[str]) -> Optional[str]:
    """Which message a status change of a night triggers (None = no message)."""
    from .quiz_results import STATUS_PUBLISHED

    was_published = was_status == STATUS_PUBLISHED
    is_published = new_status == STATUS_PUBLISHED
    if is_published:
        return EVENT_UPDATED if was_published else EVENT_PUBLISHED
    if was_published:
        return EVENT_UNPUBLISHED
    return None


def enqueue(db: Session, webhook: PubWebhook, event_type: str, body: dict, event: Optional[Event] = None,
            now: Optional[datetime] = None) -> WebhookDelivery:
    now = now or _utcnow()
    delivery = WebhookDelivery(
        uuid=body["id"], webhook_id=webhook.id, event_id=event.id if event is not None else None,
        event_type=event_type, body=_encode(body), status=STATUS_PENDING, attempts=0,
        next_attempt_at=now, created_at=now,
    )
    db.add(delivery)
    return delivery


def notify_night_change(db: Session, event: Event, was_status: Optional[str]) -> int:
    """Queue messages for a night whose results were saved (call before commit).

    ``was_status`` is the night's status before the change (None for a new
    night). Never raises: a broken webhook must not block publishing.
    """
    try:
        event_type = change_type(was_status, event.status)
        if event_type is None:
            return 0
        pub = pub_of_night(db, event)
        hooks = active_webhooks(db, pub)
        if not hooks:
            return 0
        db.flush()
        now = _utcnow()
        for hook in hooks:
            delivery_id = str(uuid.uuid4())
            enqueue(db, hook, event_type, night_payload(db, event, event_type, pub, delivery_id, now), event, now)
        return len(hooks)
    except Exception:
        logger.exception("Queueing webhooks for night %s failed", getattr(event, "id", None))
        return 0


def queue_ping(db: Session, webhook: PubWebhook) -> WebhookDelivery:
    delivery_id = str(uuid.uuid4())
    return enqueue(db, webhook, EVENT_PING, ping_payload(webhook.pub, delivery_id))


# --------------------------------------------------------------------------- #
# Sending
# --------------------------------------------------------------------------- #

def signed_headers(secret: str, delivery: WebhookDelivery, timestamp: Optional[int] = None) -> dict:
    ts = str(int(timestamp if timestamp is not None else time.time()))
    return {
        "Content-Type": "application/json; charset=utf-8",
        "User-Agent": USER_AGENT,
        TIMESTAMP_HEADER: ts,
        SIGNATURE_HEADER: compute_signature(secret, ts, delivery.body.encode("utf-8")),
        EVENT_HEADER: delivery.event_type,
        DELIVERY_HEADER: delivery.uuid,
    }


def _post(url: str, headers: dict, body: bytes, resolver: Optional[Resolver] = None,
          transport: Optional[httpx.BaseTransport] = None) -> int:
    """POST to the checked IP address of the host (no second DNS lookup)."""
    host, ip, port = resolve_public(url, resolver)
    parts = urlsplit(url)
    ip_host = f"[{ip}]" if ":" in ip else ip
    target = urlunsplit(("https", f"{ip_host}:{port}", parts.path or "/", parts.query, ""))
    headers = dict(headers, Host=host if port == 443 else f"{host}:{port}")
    with httpx.Client(timeout=TIMEOUT_SECONDS, follow_redirects=False, transport=transport,
                      trust_env=False) as client:
        response = client.post(target, content=body, headers=headers, extensions={"sni_hostname": host})
        return response.status_code


def _short(text: str) -> str:
    return " ".join(str(text).split())[:200]


def attempt(db: Session, delivery: WebhookDelivery, *, now: Optional[datetime] = None,
            resolver: Optional[Resolver] = None, transport: Optional[httpx.BaseTransport] = None) -> bool:
    """Send one claimed delivery and record the outcome. Returns True on 2xx."""
    now = now or _utcnow()
    hook = delivery.webhook
    status_code = None
    error = None
    if hook is None or not hook.is_active:
        error = "receiver_disabled"
    else:
        try:
            normalize_url(hook.url)
            status_code = _post(hook.url, signed_headers(hook.secret, delivery), delivery.body.encode("utf-8"),
                                resolver=resolver, transport=transport)
            if not 200 <= status_code < 300:
                error = f"HTTP {status_code}"
        except WebhookUrlError as exc:
            error = str(exc)
        except httpx.TimeoutException:
            error = "timeout"
        except httpx.HTTPError as exc:
            error = _short(f"{type(exc).__name__}: {exc}") or type(exc).__name__
    ok = error is None
    delivery.last_status_code = status_code
    delivery.last_error = None if ok else _short(error)
    if ok:
        delivery.status = STATUS_SENT
        delivery.delivered_at = now
        hook.last_success_at = now
    else:
        if hook is not None:
            hook.last_failure_at = now
            hook.last_error = delivery.last_error
        if error == "receiver_disabled" or delivery.attempts >= MAX_ATTEMPTS:
            delivery.status = STATUS_FAILED
        else:
            delay = RETRY_DELAYS[min(delivery.attempts, len(RETRY_DELAYS)) - 1]
            delivery.next_attempt_at = now + timedelta(seconds=delay)
    db.commit()
    return ok


def claim(db: Session, delivery: WebhookDelivery, now: datetime) -> bool:
    """Take a due delivery for this sender (lease). False if another sender was faster."""
    result = db.execute(
        update(WebhookDelivery)
        .where(WebhookDelivery.id == delivery.id, WebhookDelivery.status == STATUS_PENDING,
               WebhookDelivery.next_attempt_at <= now)
        .values(next_attempt_at=now + timedelta(seconds=LEASE_SECONDS), attempts=WebhookDelivery.attempts + 1)
        .execution_options(synchronize_session=False)
    )
    db.commit()
    if result.rowcount != 1:
        return False
    db.refresh(delivery)
    return True


def deliver_due(db: Session, *, now: Optional[datetime] = None, limit: int = BATCH,
                resolver: Optional[Resolver] = None, transport: Optional[httpx.BaseTransport] = None) -> dict:
    """Send every due delivery (oldest first). Returns counters."""
    now = now or _utcnow()
    stats = {"sent": 0, "failed": 0, "skipped": 0}
    due = (db.query(WebhookDelivery)
           .filter(WebhookDelivery.status == STATUS_PENDING, WebhookDelivery.next_attempt_at <= now)
           .order_by(WebhookDelivery.next_attempt_at, WebhookDelivery.id).limit(limit).all())
    for delivery in due:
        if not claim(db, delivery, now):
            stats["skipped"] += 1
            continue
        if attempt(db, delivery, now=now, resolver=resolver, transport=transport):
            stats["sent"] += 1
        else:
            stats["failed"] += 1
    return stats


def send_now(db: Session, delivery: WebhookDelivery, **kwargs) -> bool:
    """Claim and send one delivery right away (test button)."""
    now = kwargs.pop("now", None) or _utcnow()
    if not claim(db, delivery, now):
        return delivery.status == STATUS_SENT
    return attempt(db, delivery, now=now, **kwargs)


def retry(db: Session, delivery: WebhookDelivery, now: Optional[datetime] = None) -> None:
    """Queue a failed delivery again (same body, same delivery id, fresh attempts)."""
    delivery.status = STATUS_PENDING
    delivery.attempts = 0
    delivery.next_attempt_at = now or _utcnow()
    db.commit()


def prune(db: Session, now: Optional[datetime] = None, days: int = RETENTION_DAYS) -> int:
    cutoff = (now or _utcnow()) - timedelta(days=days)
    deleted = (db.query(WebhookDelivery)
               .filter(WebhookDelivery.created_at < cutoff, WebhookDelivery.status != STATUS_PENDING)
               .delete(synchronize_session=False))
    db.commit()
    return deleted


def recent_deliveries(db: Session, hooks: Iterable[PubWebhook], limit: int = 20) -> List[WebhookDelivery]:
    ids = [hook.id for hook in hooks]
    if not ids:
        return []
    return (db.query(WebhookDelivery).filter(WebhookDelivery.webhook_id.in_(ids))
            .order_by(WebhookDelivery.created_at.desc(), WebhookDelivery.id.desc()).limit(limit).all())


_last_prune = 0.0


def run_once() -> dict:
    """One round of the web app's background loop (own DB session)."""
    global _last_prune
    from .db import SessionLocal

    db = SessionLocal()
    try:
        stats = deliver_due(db)
        if time.monotonic() - _last_prune > 3600:
            _last_prune = time.monotonic()
            stats["pruned"] = prune(db)
        return stats
    finally:
        db.close()


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Send due LeagueLedger pub webhooks once.")
    parser.add_argument("--prune", action="store_true", help="also delete deliveries older than 30 days")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    from .db import SessionLocal

    db = SessionLocal()
    try:
        stats = deliver_due(db)
        if args.prune:
            stats["pruned"] = prune(db)
    finally:
        db.close()
    print(json.dumps(stats))
    return 0


if __name__ == "__main__":
    sys.exit(main())
