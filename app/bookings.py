"""Table booking for a pub's quiz nights: none, free reservation, or a bought table.

Three levels per pub (``Pub.booking_mode``):

* ``none``    - no reservations, first come, first served (more bar sales before the quiz).
* ``reserve`` - a team reserves a whole table from the seat plan, free of charge.
* ``tickets`` - a team buys a whole table in advance. KaufDeinQuiz collects the
  money through Stripe Checkout and pays the pub's share out
  (``Pub.pub_share_percent``, revenue share).

A booking always covers a whole table (``PubTable``) for one night. The unique
``TableBooking.slot`` ("<event_id>:<table_id>") holds the table, so two people
clicking at the same moment cannot both get it. A Stripe payment holds the table
as ``pending`` until Stripe reports the result or the hold runs out. LeagueLedger
asks Stripe itself (the guest's return page and a background job every few
minutes look up the Checkout session); a webhook is optional and only faster.

Contact details (name, e-mail) are removed ``PURGE_DAYS`` after the night;
amounts and the team name stay for the payout to the pub.

Stripe is called over its REST API with httpx (no SDK). ``STRIPE_SECRET_KEY`` is
required for the tickets mode; ``STRIPE_WEBHOOK_SECRET`` is optional (enables the
webhook endpoint for instant updates).
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import secrets
import time as time_module
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .models import Event, Pub, PubTable, TableBooking

logger = logging.getLogger(__name__)

MODE_NONE = "none"
MODE_RESERVE = "reserve"
MODE_TICKETS = "tickets"
MODES = (MODE_NONE, MODE_RESERVE, MODE_TICKETS)

RESERVED = "reserved"
PENDING = "pending"
PAID = "paid"
CANCELLED = "cancelled"
EXPIRED = "expired"
# Paid, but the table went to someone else meanwhile (should not happen: the hold
# outlasts the Stripe session). Shown to admins for a refund.
CONFLICT = "conflict"
# A paid table that was cancelled (by an admin, or because the night was called
# off): the money has to go back in Stripe. Listed under payouts until refunded.
REFUND_DUE = "refund_due"
REFUNDED = "refunded"
HOLDING = (RESERVED, PENDING, PAID)
MONEY = (PAID, CONFLICT, REFUND_DUE, REFUNDED)

# Stripe Checkout sessions live at least 30 minutes; the hold outlasts them a little.
CHECKOUT_MINUTES = 30
HOLD_GRACE_MINUTES = 5
PURGE_DAYS = 28
MAX_TABLES = 60
LABEL_MAX = 40
SEATS_MAX = 30
NOTE_MAX = 500
NAME_MAX = 100
PRICE_MAX_CENTS = 100000  # 1,000 EUR per table
DEFAULT_SHARE_PERCENT = 0

STRIPE_API = "https://api.stripe.com/v1"
SIGNATURE_TOLERANCE = 300


class BookingError(ValueError):
    """A user-facing booking problem; the message is an error code."""


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def localnow() -> datetime:
    """Event dates are stored as naive local time (Europe/Berlin)."""
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo(os.getenv("TZ_LOCAL", "Europe/Berlin"))).replace(tzinfo=None)
    except Exception:  # pragma: no cover - zoneinfo data missing
        return datetime.now()


# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #

def stripe_enabled() -> bool:
    return bool(os.getenv("STRIPE_SECRET_KEY"))


def tickets_ready(pub: Pub) -> bool:
    return stripe_enabled() and bool(pub.table_price_cents) and pub.table_price_cents > 0


def effective_mode(pub: Pub) -> str:
    """The mode guests get. Tickets without Stripe or a price fall back to no booking."""
    mode = pub.booking_mode if pub.booking_mode in MODES else MODE_NONE
    if mode == MODE_TICKETS and not tickets_ready(pub):
        return MODE_NONE
    if mode != MODE_NONE and not active_tables(pub):
        return MODE_NONE
    return mode


def active_tables(pub: Pub) -> List[PubTable]:
    return [table for table in pub.tables if table.is_active]


def share_cents(amount_cents: int, percent: Optional[int]) -> int:
    """The pub's part of a ticket, rounded down to the cent."""
    percent = max(0, min(100, percent or 0))
    return amount_cents * percent // 100


def parse_price(text: str) -> Optional[int]:
    """'49', '49,90' or '49.90' -> cents; empty -> None."""
    text = (text or "").strip().replace("€", "").replace(" ", "")
    if not text:
        return None
    if not re.fullmatch(r"\d{1,4}([.,]\d{1,2})?", text):
        raise BookingError("invalid_price")
    euros, _, cents = text.replace(",", ".").partition(".")
    value = int(euros) * 100 + int((cents + "00")[:2])
    if value <= 0 or value > PRICE_MAX_CENTS:
        raise BookingError("invalid_price")
    return value


def format_price(cents: Optional[int]) -> str:
    if not cents:
        return ""
    return f"{cents // 100},{cents % 100:02d}"


def parse_share(text: str) -> Optional[int]:
    text = (text or "").strip().rstrip("%").strip()
    if not text:
        return None
    if not text.isdigit() or int(text) > 100:
        raise BookingError("invalid_share")
    return int(text)


# --------------------------------------------------------------------------- #
# Seat plan
# --------------------------------------------------------------------------- #

@dataclass
class TableSpec:
    label: str
    seats: int


def parse_tables(text: str) -> List[TableSpec]:
    """One table per line: 'Label: seats', e.g. 'Table 1: 6' or 'Window: 4'."""
    specs: List[TableSpec] = []
    seen = set()
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        label, sep, seats = line.rpartition(":")
        label = " ".join(label.split())
        if not sep or not label or not seats.strip().isdigit():
            raise BookingError("invalid_tables")
        count = int(seats.strip())
        if len(label) > LABEL_MAX or not 1 <= count <= SEATS_MAX:
            raise BookingError("invalid_tables")
        if label.casefold() in seen:
            raise BookingError("duplicate_table")
        seen.add(label.casefold())
        specs.append(TableSpec(label, count))
    if len(specs) > MAX_TABLES:
        raise BookingError("too_many_tables")
    return specs


def tables_as_text(pub: Pub) -> str:
    return "\n".join(f"{table.label}: {table.seats}" for table in active_tables(pub))


def apply_tables(db: Session, pub: Pub, specs: List[TableSpec]) -> None:
    """Sync the seat plan. Tables are matched by label so bookings keep their table;
    a table that is no longer listed is deactivated (its past bookings stay)."""
    by_label: Dict[str, PubTable] = {table.label.casefold(): table for table in pub.tables}
    wanted = set()
    for position, spec in enumerate(specs):
        key = spec.label.casefold()
        wanted.add(key)
        table = by_label.get(key)
        if table is None:
            table = PubTable(label=spec.label, seats=spec.seats, position=position, is_active=True)
            pub.tables.append(table)
        else:
            table.label, table.seats, table.position, table.is_active = spec.label, spec.seats, position, True
    for key, table in by_label.items():
        if key not in wanted:
            table.is_active = False


# --------------------------------------------------------------------------- #
# Bookings
# --------------------------------------------------------------------------- #

def new_token() -> Tuple[str, str]:
    token = secrets.token_urlsafe(24)
    return token, hash_token(token)


def hash_token(token: str) -> str:
    return hashlib.sha256((token or "").encode()).hexdigest()


def by_token(db: Session, token: str) -> Optional[TableBooking]:
    if not token or len(token) > 100:
        return None
    return db.query(TableBooking).filter(TableBooking.token_hash == hash_token(token)).first()


def slot_key(event_id: int, table_id: int) -> str:
    return f"{event_id}:{table_id}"


def release_expired(db: Session) -> int:
    """Free tables whose payment hold ran out (one conditional UPDATE, so a payment
    confirmed at the same moment is never overwritten)."""
    count = (db.query(TableBooking)
             .filter(TableBooking.status == PENDING, TableBooking.hold_until != None,  # noqa: E711
                     TableBooking.hold_until < utcnow())
             .update({TableBooking.status: EXPIRED, TableBooking.slot: None}, synchronize_session=False))
    db.commit()
    return count


def purge_contacts(db: Session) -> int:
    """Remove names and e-mail addresses ``PURGE_DAYS`` after the night."""
    cutoff = localnow() - timedelta(days=PURGE_DAYS)
    rows = (db.query(TableBooking)
            .join(Event, Event.id == TableBooking.event_id)
            .filter(Event.event_date < cutoff,
                    (TableBooking.email != None) | (TableBooking.contact_name != None))  # noqa: E711
            .all())
    for booking in rows:
        booking.email = None
        booking.contact_name = None
    if rows:
        db.commit()
    return len(rows)


def housekeeping(db: Session, *, ask_stripe: bool = False) -> List[int]:
    """Free run-out holds and purge old contacts; with ``ask_stripe`` (background job
    only, never on a page view) first ask Stripe about open payments. Returns the ids
    of bookings that became paid (for the confirmation mail)."""
    paid = sync_open_payments(db) if ask_stripe and stripe_enabled() else []
    release_expired(db)
    purge_contacts(db)
    return paid


def run_housekeeping() -> List[int]:
    """For the background job: own session, never raises."""
    from .db import SessionLocal
    db = SessionLocal()
    try:
        return housekeeping(db, ask_stripe=True)
    except Exception:  # database down etc.: try again next round
        logger.exception("Booking housekeeping failed")
        db.rollback()
        return []
    finally:
        db.close()


def to_utc(local: datetime) -> datetime:
    """Naive Berlin time (event dates) -> naive UTC (hold_until, created_at)."""
    try:
        from zoneinfo import ZoneInfo
        zone = ZoneInfo(os.getenv("TZ_LOCAL", "Europe/Berlin"))
        return local.replace(tzinfo=zone).astimezone(timezone.utc).replace(tzinfo=None)
    except Exception:  # pragma: no cover
        return local


def night_bookings(db: Session, event_id: int) -> Dict[int, TableBooking]:
    """Table id -> the booking that holds it for this night."""
    rows = (db.query(TableBooking)
            .filter(TableBooking.event_id == event_id, TableBooking.status.in_(HOLDING))
            .all())
    return {booking.pub_table_id: booking for booking in rows}


def bookable(event: Event) -> bool:
    """Bookings close when the quiz starts."""
    return event.event_date > localnow()


def create_booking(db: Session, pub: Pub, event: Event, table_id: int, *, team_name: str,
                   contact_name: str, email: str, persons: int,
                   language: Optional[str] = None) -> Tuple[TableBooking, str]:
    """Hold a table: ``reserved`` (free) or ``pending`` (until paid). Returns booking + token."""
    mode = effective_mode(pub)
    if mode == MODE_NONE:
        raise BookingError("no_booking")
    if not bookable(event):
        raise BookingError("closed")
    table = next((t for t in active_tables(pub) if t.id == table_id), None)
    if table is None:
        raise BookingError("no_table")
    team_name = " ".join((team_name or "").split())[:NAME_MAX]
    contact_name = " ".join((contact_name or "").split())[:NAME_MAX]
    email = (email or "").strip()[:100]
    if not team_name:
        raise BookingError("team_required")
    if not contact_name:
        raise BookingError("name_required")
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise BookingError("invalid_email")
    if not 1 <= persons <= table.seats:
        raise BookingError("too_many_persons")
    # One table per e-mail address and night: nobody blocks the whole seat plan.
    if db.query(TableBooking.id).filter(TableBooking.event_id == event.id,
                                        TableBooking.status.in_(HOLDING),
                                        func.lower(TableBooking.email) == email.lower()).first():
        raise BookingError("already_booked")
    token, token_hash = new_token()
    booking = TableBooking(
        event_id=event.id, pub_table_id=table.id, slot=slot_key(event.id, table.id),
        team_name=team_name, contact_name=contact_name, email=email, persons=persons, token_hash=token_hash,
        language="en" if language == "en" else "de",
    )
    if mode == MODE_RESERVE:
        booking.status = RESERVED
    else:
        booking.status = PENDING
        booking.amount_cents = pub.table_price_cents
        booking.pub_share_cents = share_cents(pub.table_price_cents, pub.pub_share_percent)
        booking.hold_until = utcnow() + timedelta(minutes=CHECKOUT_MINUTES + HOLD_GRACE_MINUTES)
    db.add(booking)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise BookingError("taken") from None
    return booking, token


def cancel_booking(db: Session, booking: TableBooking) -> None:
    """Free the table. A paid table becomes ``refund_due`` (money goes back via Stripe)."""
    if booking.status == PENDING and booking.stripe_session_id:
        expire_checkout(booking.stripe_session_id)  # best effort; the webhook flags late payments
    booking.status = REFUND_DUE if booking.status == PAID else CANCELLED
    booking.slot, booking.cancelled_at = None, utcnow()
    db.commit()


def cancel_night_bookings(db: Session, event: Event) -> int:
    """The night is called off: free every table; paid ones become ``refund_due``."""
    rows = db.query(TableBooking).filter(TableBooking.event_id == event.id,
                                         TableBooking.status.in_(HOLDING)).all()
    for booking in rows:
        booking.status = REFUND_DUE if booking.status == PAID else CANCELLED
        booking.slot, booking.cancelled_at = None, utcnow()
    return len(rows)


def has_bookings(db: Session, event: Event) -> bool:
    return db.query(TableBooking.id).filter(TableBooking.event_id == event.id,
                                            TableBooking.status.in_(HOLDING)).first() is not None


def guest_can_cancel(booking: TableBooking) -> bool:
    """Free reservations can be cancelled by the guest until the quiz starts.
    Bought tables are not refunded automatically (like other ticketed quizzes)."""
    return booking.status == RESERVED and booking.event is not None and bookable(booking.event)


def mark_paid(db: Session, booking: TableBooking) -> bool:
    """Payment confirmed. Returns True only for the delivery that made the change, so
    replayed or parallel webhooks send no second mail.

    Only ``pending``/``expired`` bookings can become paid; a cancelled one stays
    cancelled but is flagged ``refund_due``. If the hold had run out and the table
    went to someone else, the booking becomes ``conflict`` (refund needed).
    """
    booking_id = booking.id
    now = utcnow()
    query = db.query(TableBooking).filter(TableBooking.id == booking_id)
    try:
        changed = query.filter(TableBooking.status.in_((PENDING, EXPIRED))).update(
            {TableBooking.status: PAID, TableBooking.paid_at: now, TableBooking.hold_until: None,
             TableBooking.slot: slot_key(booking.event_id, booking.pub_table_id)},
            synchronize_session=False)
        db.commit()
    except IntegrityError:
        db.rollback()
        changed = query.filter(TableBooking.status.in_((PENDING, EXPIRED))).update(
            {TableBooking.status: CONFLICT, TableBooking.paid_at: now, TableBooking.hold_until: None,
             TableBooking.slot: None}, synchronize_session=False)
        db.commit()
        if changed:
            logger.warning("Booking %s paid after its table was taken; refund needed", booking_id)
        return False
    if not changed:
        flagged = query.filter(TableBooking.status == CANCELLED, TableBooking.paid_at == None).update(  # noqa: E711
            {TableBooking.status: REFUND_DUE, TableBooking.paid_at: now}, synchronize_session=False)
        db.commit()
        if flagged:
            logger.warning("Booking %s paid after it was cancelled; refund needed", booking_id)
    db.expire_all()
    return bool(changed)


def mark_expired(db: Session, booking: TableBooking) -> bool:
    changed = (db.query(TableBooking)
               .filter(TableBooking.id == booking.id, TableBooking.status == PENDING)
               .update({TableBooking.status: EXPIRED, TableBooking.slot: None}, synchronize_session=False))
    db.commit()
    db.expire_all()
    return bool(changed)


def payout_summary(db: Session, table_ids: List[int]) -> Dict[str, int]:
    """Totals over all sold tables of the pub (SQL sums, not limited to the listed rows)."""
    summary = {"count": 0, "gross": 0, "pub_share": 0, "open": 0, "refunds": 0}
    if not table_ids:
        return summary
    base = db.query(TableBooking).filter(TableBooking.pub_table_id.in_(table_ids))
    count, gross, share = (base.filter(TableBooking.status == PAID)
                           .with_entities(func.count(TableBooking.id), func.coalesce(func.sum(TableBooking.amount_cents), 0),
                                          func.coalesce(func.sum(TableBooking.pub_share_cents), 0)).one())
    open_share = (base.filter(TableBooking.status == PAID, TableBooking.paid_out_at == None)  # noqa: E711
                  .with_entities(func.coalesce(func.sum(TableBooking.pub_share_cents), 0)).scalar())
    refunds = (base.filter(TableBooking.status.in_((REFUND_DUE, CONFLICT)))
               .with_entities(func.count(TableBooking.id)).scalar())
    summary.update(count=int(count), gross=int(gross), pub_share=int(share), open=int(open_share),
                   refunds=int(refunds))
    return summary


# --------------------------------------------------------------------------- #
# Stripe (REST over httpx)
# --------------------------------------------------------------------------- #

class StripeError(RuntimeError):
    pass


def create_checkout(booking: TableBooking, pub: Pub, event: Event, table: PubTable, *,
                    success_url: str, cancel_url: str, lang: str) -> Tuple[str, str]:
    """Start a Stripe Checkout session for the table. Returns (session id, payment URL)."""
    import httpx

    expires = int(time_module.time()) + CHECKOUT_MINUTES * 60 + 30
    name = f"Quiz {pub.name} {event.event_date.strftime('%d.%m.%Y')} - {table.label}"
    data = {
        "mode": "payment",
        "line_items[0][quantity]": "1",
        "line_items[0][price_data][currency]": "eur",
        "line_items[0][price_data][unit_amount]": str(booking.amount_cents),
        "line_items[0][price_data][product_data][name]": name[:250],
        "customer_email": booking.email,
        "client_reference_id": str(booking.id),
        "metadata[booking_id]": str(booking.id),
        "metadata[pub]": pub.slug,
        "metadata[event_id]": str(event.id),
        "payment_intent_data[metadata][booking_id]": str(booking.id),
        "invoice_creation[enabled]": "true",
        "locale": "en" if lang == "en" else "de",
        "expires_at": str(expires),
        "success_url": success_url,
        "cancel_url": cancel_url,
    }
    try:
        response = httpx.post(
            f"{STRIPE_API}/checkout/sessions", data=data, timeout=15,
            auth=(os.environ["STRIPE_SECRET_KEY"], ""),
            headers={"Idempotency-Key": f"table-booking-{booking.id}"},
        )
    except httpx.HTTPError as exc:
        raise StripeError(f"Stripe not reachable: {exc.__class__.__name__}") from None
    if response.status_code >= 400:
        message = ""
        try:
            message = response.json().get("error", {}).get("message", "")
        except ValueError:
            pass
        raise StripeError(f"Stripe error {response.status_code}: {message[:200]}")
    try:
        body = response.json()
        return body["id"], body["url"]
    except (ValueError, KeyError, TypeError):
        raise StripeError("Unexpected answer from Stripe") from None


def expire_checkout(session_id: str) -> bool:
    """Close an open Checkout session so it can no longer be paid. Best effort."""
    import httpx

    if not session_id or not os.getenv("STRIPE_SECRET_KEY"):
        return False
    try:
        response = httpx.post(f"{STRIPE_API}/checkout/sessions/{session_id}/expire", timeout=10,
                              auth=(os.environ["STRIPE_SECRET_KEY"], ""))
    except httpx.HTTPError:
        logger.warning("Could not expire Stripe session (network)")
        return False
    # 400 = already completed or expired: nothing left to close.
    return response.status_code < 300


def fetch_checkout(session_id: str) -> Optional[dict]:
    """Look up a Checkout session. None if Stripe can't be asked right now."""
    import httpx

    if not session_id or not os.getenv("STRIPE_SECRET_KEY"):
        return None
    try:
        response = httpx.get(f"{STRIPE_API}/checkout/sessions/{session_id}", timeout=10,
                             auth=(os.environ["STRIPE_SECRET_KEY"], ""))
    except httpx.HTTPError:
        logger.warning("Could not look up Stripe session (network)")
        return None
    if response.status_code >= 400:
        logger.warning("Stripe session lookup failed with %s", response.status_code)
        return None
    try:
        body = response.json()
    except ValueError:
        return None
    return body if isinstance(body, dict) and body.get("id") == session_id else None


def sync_booking(db: Session, booking: TableBooking) -> Optional[TableBooking]:
    """Ask Stripe about this booking's payment (no webhook needed). Returns the
    booking if this call made it paid (then the caller sends the mail)."""
    if booking.status not in (PENDING, EXPIRED) or not booking.stripe_session_id or booking.paid_at:
        return None
    session = fetch_checkout(booking.stripe_session_id)
    if session is None:
        return None
    kind = {"complete": "checkout.session.completed",
            "expired": "checkout.session.expired"}.get(session.get("status"))
    if kind is None:  # still open: the guest may still be paying
        return None
    session.setdefault("object", "checkout.session")
    return handle_stripe_event(db, {"type": kind, "data": {"object": session}})


SYNC_LIMIT = 50
SYNC_RECENT = timedelta(hours=2)


def sync_open_payments(db: Session) -> List[int]:
    """Background check of open payments: every pending booking, plus bookings whose
    hold ran out in the last two hours (a late payment still counts, or flags a refund)."""
    recent = utcnow() - SYNC_RECENT
    rows = (db.query(TableBooking)
            .filter(TableBooking.stripe_session_id != None, TableBooking.paid_at == None,  # noqa: E711
                    (TableBooking.status == PENDING)
                    | ((TableBooking.status == EXPIRED) & (TableBooking.created_at >= recent)))
            .order_by(TableBooking.id.desc()).limit(SYNC_LIMIT).all())
    paid = []
    for booking in rows:
        try:
            result = sync_booking(db, booking)
        except Exception:
            logger.exception("Stripe sync failed for booking %s", booking.id)
            db.rollback()
            continue
        if result is not None:
            paid.append(result.id)
    return paid


def verify_signature(payload: bytes, header: Optional[str], secret: str,
                     tolerance: int = SIGNATURE_TOLERANCE, now: Optional[int] = None) -> bool:
    """Check a ``Stripe-Signature`` header (t=..., v1=...) against the raw body."""
    if not header or not secret:
        return False
    timestamp, signatures = None, []
    for part in header.split(","):
        key, _, value = part.strip().partition("=")
        if key == "t":
            timestamp = value
        elif key == "v1":
            signatures.append(value)
    if not timestamp or not timestamp.isdigit() or not signatures:
        return False
    if abs((now if now is not None else int(time_module.time())) - int(timestamp)) > tolerance:
        return False
    expected = hmac.new(secret.encode(), timestamp.encode() + b"." + payload, hashlib.sha256).hexdigest()
    return any(hmac.compare_digest(expected, signature) for signature in signatures)


def handle_stripe_event(db: Session, event: dict) -> Optional[TableBooking]:
    """Apply a verified Stripe event. Returns the booking that became paid (for the mail)."""
    kind = event.get("type")
    session = (event.get("data") or {}).get("object") or {}
    session_id = session.get("id")
    if not session_id or session.get("object") != "checkout.session":
        return None
    booking = db.query(TableBooking).filter(TableBooking.stripe_session_id == session_id).first()
    if booking is None:
        # The session id may not have been saved (crash right after creating the session):
        # match by our own reference, but only if amount and currency fit.
        reference = str(session.get("client_reference_id") or (session.get("metadata") or {}).get("booking_id") or "")
        candidate = db.get(TableBooking, int(reference)) if reference.isdigit() else None
        if (candidate is not None and candidate.stripe_session_id is None
                and session.get("amount_total") == candidate.amount_cents
                and (session.get("currency") or "").lower() == "eur"):
            candidate.stripe_session_id = session_id
            db.commit()
            booking = candidate
        else:
            if session.get("payment_status") == "paid":
                logger.error("Paid Stripe session matches no table booking (reference %r)", reference[:20])
            return None
    if kind in ("checkout.session.completed", "checkout.session.async_payment_succeeded"):
        if session.get("payment_status") in ("paid", "no_payment_required"):
            return db.get(TableBooking, booking.id) if mark_paid(db, booking) else None
        # Delayed payment method (e.g. SEPA): keep the table until the night starts.
        if booking.status == PENDING and booking.event is not None:
            booking.hold_until = to_utc(booking.event.event_date)
            db.commit()
        return None
    if kind in ("checkout.session.expired", "checkout.session.async_payment_failed"):
        mark_expired(db, booking)
    return None
