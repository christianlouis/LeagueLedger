#!/usr/bin/env python3
"""Table booking pages (see ``app.bookings``).

Public (on the main address; the pub's own domain links here, because forms need
the session for their CSRF token):

* ``GET/POST /pubs/{slug}/book/{event_id}`` - seat plan of the night and the form.
* ``GET /bookings/{token}`` - the guest's booking (link from the mail).
* ``POST /bookings/{token}/cancel`` - cancel a free reservation.
* ``POST /api/stripe/webhook`` - payment results from Stripe (signed).

For the pub (``/quizmaster/pubs/{id}/bookings``): settings (mode, seat plan,
price; the revenue share only admins), bookings per night, cancel, payout.
"""
from __future__ import annotations

import json
import logging
import os
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from .. import admin_audit, custom_domains
from .. import bookings as bk
from ..i18n import request_language, translate
from ..models import Event, Pub, TableBooking
from ..share_image import MAX_PLAN_UPLOAD, normalize_seat_plan
from ..showcase import can_edit_showcase, can_post_for_pub, date_label, time_label, upcoming_pub_nights
from ..templates_config import templates
from ..utils.mail import html_to_plain_text, render_mail, safe_header, send_email
from ..utils.rate_limit import RateLimiter, client_key
from .pub_pages import _load, get_db, pub_by_slug, pub_url
from .quizmaster import csrf_token, csrf_valid, current_user, login_redirect

logger = logging.getLogger(__name__)

router = APIRouter()          # /pubs
guest_router = APIRouter()    # /bookings
webhook_router = APIRouter()  # /api/stripe
manage_router = APIRouter()   # /quizmaster/pubs

booking_limiter = RateLimiter(max_requests=8, window_seconds=600)

ERRORS = {
    "csrf": "Your form has expired. Please reload the page and try again.",
    "rate_limited": "Too many bookings from your connection. Please try again in a few minutes.",
    "no_booking": "This pub does not take bookings: first come, first served.",
    "closed": "Bookings for this night are closed.",
    "no_table": "Please pick a table.",
    "taken": "Somebody was faster: this table is gone. Please pick another one.",
    "team_required": "Please enter your team name.",
    "name_required": "Please enter your name.",
    "invalid_email": "Please enter a valid e-mail address.",
    "too_many_persons": "Too many people for this table. Please pick a bigger one.",
    "invalid_persons": "Please enter how many of you are coming.",
    "already_booked": "This e-mail address already has a table for this night.",
    "privacy": "Please agree to the processing of your details for the booking.",
    "payment_failed": "The payment could not be started. Please try again later.",
    "plan_invalid": "The seat plan picture could not be read. Please upload a JPEG, PNG or WebP image up to 8 MB.",
    "invalid_price": "Please enter a price per table like 49 or 49,90.",
    "invalid_share": "Please enter the pub's share as a percentage between 0 and 100.",
    "invalid_tables": "One table per line, like “Table 1: 6” (name, colon, seats; at most 30 seats).",
    "duplicate_table": "Every table needs its own name.",
    "too_many_tables": "At most 60 tables.",
    "price_required": "Tickets need a price per table.",
    "stripe_missing": "Online payment is not set up on this server yet, so tickets cannot be sold.",
    "tables_required": "Please enter the tables of the seat plan.",
}

MODE_LABELS = {
    bk.MODE_NONE: "No reservations (first come, first served)",
    bk.MODE_RESERVE: "Reservation with table choice (free)",
    bk.MODE_TICKETS: "Tickets: a whole table is bought in advance",
}


def _base() -> str:
    return custom_domains.canonical_base().rstrip("/")


def _night(db: Session, pub: Pub, event_id: int) -> Optional[Event]:
    return next((event for event in upcoming_pub_nights(db, pub, limit=60) if event.id == event_id), None)


def _money(cents: Optional[int]) -> str:
    return bk.format_price(cents or 0) + " €" if cents else "0,00 €"


# --------------------------------------------------------------------------- #
# Public booking page
# --------------------------------------------------------------------------- #

def _book_page(request, db, pub, event, *, values=None, error=None, status_code=200):
    lang = request_language(request)
    taken = bk.night_bookings(db, event.id)
    return templates.TemplateResponse(
        "book.html",
        {"request": request, "user": current_user(request, db), "pub": pub, "event": event, "mode": bk.effective_mode(pub),
         "tables": bk.active_tables(pub), "taken": taken, "values": values or {}, "error": error,
         "csrf_token": csrf_token(request), "open": bk.bookable(event), "price": _money(pub.table_price_cents),
         "date_label": date_label(event, lang), "time_label": time_label(event, lang),
         "page_url": pub_url(request, pub), "purge_days": bk.PURGE_DAYS},
        status_code=status_code,
    )


@router.get("/{slug}/seat-plan")
def seat_plan_image(slug: str, db: Session = Depends(get_db)):
    """The pub's seat plan picture (public: it is shown on the booking page)."""
    pub = pub_by_slug(db, slug)
    if pub is None or not pub.seat_plan_image_type or pub.seat_plan_image is None:
        return Response(status_code=404)
    return Response(content=pub.seat_plan_image, media_type=pub.seat_plan_image_type,
                    headers={"Cache-Control": "public, max-age=3600",
                             "X-Content-Type-Options": "nosniff"})


@router.get("/{slug}/book/{event_id}", response_class=HTMLResponse)
def booking_page(request: Request, slug: str, event_id: int, db: Session = Depends(get_db)):
    if getattr(request.state, "pub_domain_slug", None):
        return RedirectResponse(url=f"{_base()}/pubs/{slug}/book/{event_id}", status_code=302)
    pub = pub_by_slug(db, slug)
    event = _night(db, pub, event_id) if pub is not None else None
    if event is None:
        return Response(status_code=404)
    bk.housekeeping(db)
    return _book_page(request, db, pub, event)


@router.post("/{slug}/book/{event_id}", response_class=HTMLResponse)
async def submit_booking(request: Request, slug: str, event_id: int, background_tasks: BackgroundTasks,
                         db: Session = Depends(get_db)):
    pub = pub_by_slug(db, slug)
    event = _night(db, pub, event_id) if pub is not None else None
    if event is None:
        return Response(status_code=404)
    form = await request.form()
    values = {key: (form.get(key) or "").strip() for key in ("table_id", "team_name", "contact_name", "email",
                                                              "persons")}
    values["privacy"] = form.get("privacy") == "1"

    def fail(code: str, status_code: int = 400):
        return _book_page(request, db, pub, event, values=values, error=ERRORS[code], status_code=status_code)

    if not csrf_valid(request, form.get("csrf_token")):
        return fail("csrf", 403)
    if not values["privacy"]:
        return fail("privacy")
    if not booking_limiter.allow(client_key(request)):
        return fail("rate_limited", 429)
    bk.release_expired(db)
    try:
        table_id = int(values["table_id"] or 0)
    except ValueError:
        return fail("no_table")
    try:
        persons = int(values["persons"] or 0)
    except ValueError:
        return fail("invalid_persons")
    try:
        booking, token = bk.create_booking(db, pub, event, table_id, team_name=values["team_name"],
                                           contact_name=values["contact_name"], email=values["email"],
                                           persons=persons, language=request_language(request))
    except bk.BookingError as exc:
        return fail(str(exc), 409 if str(exc) == "taken" else 400)

    lang = request_language(request)
    status_url = f"{_base()}/bookings/{token}"
    if booking.status == bk.RESERVED:
        await send_booking_mail(booking, pub, event, status_url, lang, background_tasks)
        return RedirectResponse(url=f"/bookings/{token}?new=1", status_code=303)

    table = booking.table
    try:
        session_id, pay_url = await run_in_threadpool(
            bk.create_checkout, booking, pub, event, table,
            success_url=f"{status_url}?paid=1", cancel_url=f"{status_url}?aborted=1", lang=lang)
    except bk.StripeError as exc:
        logger.error("Stripe checkout for booking %s failed: %s", booking.id, exc)
        bk.mark_expired(db, booking)
        return fail("payment_failed", 502)
    booking.stripe_session_id = session_id
    db.commit()
    return RedirectResponse(url=pay_url, status_code=303)


async def send_booking_mail(booking: TableBooking, pub: Pub, event: Event, status_url: Optional[str], lang: str,
                            background_tasks: BackgroundTasks) -> None:
    if not booking.email:
        return
    html = render_mail(
        "email/table_booking.html", lang, booking=booking, pub=pub, event=event, table=booking.table,
        status_url=status_url, date_label=date_label(event, lang), time_label=time_label(event, lang),
        amount=_money(booking.amount_cents), paid=booking.status == bk.PAID,
        page_url=f"{_base()}/pubs/{pub.slug}",
    )
    subject = translate("Your table at %(pub)s on %(date)s", lang) % {
        "pub": pub.name, "date": event.event_date.strftime("%d.%m.%Y")}
    await send_email(email_to=booking.email, subject=safe_header(subject), html_content=html,
                     plain_text_content=html_to_plain_text(html), background_tasks=background_tasks)


# --------------------------------------------------------------------------- #
# Guest's own booking
# --------------------------------------------------------------------------- #

@guest_router.get("/{token}", response_class=HTMLResponse)
async def booking_status(request: Request, token: str, background_tasks: BackgroundTasks,
                         db: Session = Depends(get_db)):
    booking = bk.by_token(db, token)
    if booking is None:
        return Response(status_code=404)
    if (booking.status == bk.PENDING and request.query_params.get("aborted") != "1"
            and bk.stripe_enabled()):
        # Ask Stripe directly (works without a webhook): back from a successful payment
        # the table is confirmed right away.
        paid = await run_in_threadpool(bk.sync_booking, db, booking)
        if paid is not None and paid.status == bk.PAID:
            await send_booking_mail(paid, paid.table.pub, paid.event, f"{_base()}/bookings/{token}",
                                    paid.language or "de", background_tasks)
    bk.release_expired(db)
    booking = bk.by_token(db, token)
    if request.query_params.get("aborted") == "1" and booking.status == bk.PENDING:
        # Back from Stripe without paying: close the Stripe session, then free the table so
        # the team can start again. If Stripe can't close it (e.g. just paid), keep the hold.
        if await run_in_threadpool(bk.expire_checkout, booking.stripe_session_id):
            bk.mark_expired(db, booking)
            booking = bk.by_token(db, token)
    event = booking.event
    pub = booking.table.pub
    lang = request_language(request)
    return templates.TemplateResponse(
        "booking_status.html",
        {"request": request, "user": current_user(request, db), "booking": booking, "pub": pub, "event": event,
         "table": booking.table, "token": token, "csrf_token": csrf_token(request),
         "can_cancel": bk.guest_can_cancel(booking), "amount": _money(booking.amount_cents),
         "date_label": date_label(event, lang), "time_label": time_label(event, lang),
         "new": request.query_params.get("new") == "1", "paid_return": request.query_params.get("paid") == "1",
         "aborted": request.query_params.get("aborted") == "1" and booking.status == bk.EXPIRED, "page_url": pub_url(request, pub)},
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


@guest_router.post("/{token}/cancel")
async def guest_cancel(request: Request, token: str, db: Session = Depends(get_db)):
    booking = bk.by_token(db, token)
    if booking is None:
        return Response(status_code=404)
    form = await request.form()
    if csrf_valid(request, form.get("csrf_token")) and bk.guest_can_cancel(booking):
        bk.cancel_booking(db, booking)
    return RedirectResponse(url=f"/bookings/{token}", status_code=303)


# --------------------------------------------------------------------------- #
# Stripe webhook
# --------------------------------------------------------------------------- #

@webhook_router.post("/webhook")
async def stripe_webhook(request: Request, background_tasks: BackgroundTasks, db: Session = Depends(get_db)):
    secret = os.getenv("STRIPE_WEBHOOK_SECRET", "")
    payload = await request.body()
    if not secret or not bk.verify_signature(payload, request.headers.get("stripe-signature"), secret):
        return JSONResponse({"error": "invalid signature"}, status_code=400)
    try:
        event = json.loads(payload)
    except ValueError:
        return JSONResponse({"error": "invalid payload"}, status_code=400)
    paid = bk.handle_stripe_event(db, event)
    if paid is not None and paid.status == bk.PAID:
        # Only the hash of the guest's link is stored, so the paid mail links the pub page.
        await send_booking_mail(paid, paid.table.pub, paid.event, None, paid.language or "de", background_tasks)
    return JSONResponse({"received": True})


async def mail_paid_bookings(booking_ids) -> None:
    """Confirmation mails for payments the background job found (no request around)."""
    if not booking_ids:
        return
    from ..db import SessionLocal
    tasks = BackgroundTasks()
    db = SessionLocal()
    try:
        for booking_id in booking_ids:
            booking = db.get(TableBooking, booking_id)
            if booking is not None and booking.status == bk.PAID:
                await send_booking_mail(booking, booking.table.pub, booking.event, None,
                                        booking.language or "de", tasks)
    finally:
        db.close()
    await tasks()


# --------------------------------------------------------------------------- #
# Management
# --------------------------------------------------------------------------- #

def _manage_page(request, db, user, pub, *, values=None, error=None, message=None, status_code=200):
    can_settings = can_edit_showcase(db, user, pub)
    if values is None:
        values = {"booking_mode": pub.booking_mode or bk.MODE_NONE, "tables": bk.tables_as_text(pub),
                  "table_price": bk.format_price(pub.table_price_cents),
                  "pub_share_percent": "" if pub.pub_share_percent is None else str(pub.pub_share_percent),
                  "booking_note": pub.booking_note or ""}
    nights = []
    pub_nights = upcoming_pub_nights(db, pub, limit=12)
    from ..night_signups import signups_by_event

    signed = signups_by_event(db, [event.id for event in pub_nights])
    for event in pub_nights:
        held = bk.night_bookings(db, event.id)
        # Tables taken out of the plan still show while they hold a booking.
        tables = [table for table in pub.tables if table.is_active or table.id in held]
        nights.append({"event": event, "rows": [(table, held.get(table.id)) for table in tables],
                       "count": len(held), "persons": sum(b.persons for b in held.values()),
                       "signed": signed.get(event.id, [])})
    table_ids = [table.id for table in pub.tables]
    money = []
    if table_ids:
        money = (db.query(TableBooking)
                 .filter(TableBooking.pub_table_id.in_(table_ids), TableBooking.status.in_(bk.MONEY))
                 .order_by(TableBooking.paid_at.desc()).limit(200).all())
    lang = request_language(request)
    return templates.TemplateResponse(
        "quizmaster/pub_bookings.html",
        {"request": request, "user": user, "pub": pub, "values": values, "error": error, "message": message,
         "csrf_token": csrf_token(request), "can_settings": can_settings, "nights": nights,
         "modes": MODE_LABELS, "effective_mode": bk.effective_mode(pub), "stripe_enabled": bk.stripe_enabled(),
         "money": money, "summary": bk.payout_summary(db, table_ids), "money_fmt": _money,
         "date_label": lambda event: date_label(event, lang), "time_label": lambda event: time_label(event, lang),
         "public_url": pub_url(request, pub)},
        status_code=status_code,
    )


def _manage_access(request, db, pub_id):
    user = current_user(request, db)
    if not user:
        return None, None, login_redirect(request)
    pub = _load(db, pub_id)
    if pub is None or not can_post_for_pub(db, user, pub):
        return user, None, RedirectResponse(url="/quizmaster/", status_code=303)
    return user, pub, None


@manage_router.get("/{pub_id}/bookings", response_class=HTMLResponse)
async def manage_bookings(request: Request, pub_id: int, db: Session = Depends(get_db)):
    user, pub, redirect = _manage_access(request, db, pub_id)
    if redirect:
        return redirect
    bk.housekeeping(db)
    messages = {"saved": "Booking settings saved.", "cancelled": "Booking cancelled.",
                "paid_out": "Marked as paid out.", "refunded": "Marked as refunded."}
    return _manage_page(request, db, user, pub, message=messages.get(request.query_params.get("msg")))


@manage_router.post("/{pub_id}/bookings", response_class=HTMLResponse)
async def save_booking_settings(request: Request, pub_id: int, db: Session = Depends(get_db)):
    user, pub, redirect = _manage_access(request, db, pub_id)
    if redirect:
        return redirect
    if not can_edit_showcase(db, user, pub):
        return RedirectResponse(url=f"/quizmaster/pubs/{pub.id}/bookings", status_code=303)
    form = await request.form()
    values = {
        "booking_mode": form.get("booking_mode") if form.get("booking_mode") in bk.MODES else bk.MODE_NONE,
        "tables": (form.get("tables") or "")[:4000],
        "table_price": (form.get("table_price") or "").strip()[:20],
        "pub_share_percent": (form.get("pub_share_percent") or "").strip()[:5],
        "booking_note": " ".join((form.get("booking_note") or "").split())[:bk.NOTE_MAX],
    }

    def fail(code: str, status_code: int = 400):
        return _manage_page(request, db, user, pub, values=values, error=ERRORS[code], status_code=status_code)

    if not csrf_valid(request, form.get("csrf_token")):
        return fail("csrf", 403)
    try:
        specs = bk.parse_tables(values["tables"])
        price = bk.parse_price(values["table_price"])
        share = bk.parse_share(values["pub_share_percent"]) if user.is_admin else pub.pub_share_percent
    except bk.BookingError as exc:
        return fail(str(exc))
    mode = values["booking_mode"]
    if mode != bk.MODE_NONE and not specs:
        return fail("tables_required")
    if mode == bk.MODE_TICKETS and not price:
        return fail("price_required")
    if mode == bk.MODE_TICKETS and not bk.stripe_enabled():
        return fail("stripe_missing")
    plan = None
    upload = form.get("seat_plan_image")
    if upload is not None and getattr(upload, "filename", ""):
        data = await upload.read(MAX_PLAN_UPLOAD + 1)
        try:
            plan = await run_in_threadpool(normalize_seat_plan, data)
        except ValueError:
            return fail("plan_invalid")
    bk.apply_tables(db, pub, specs)
    if plan is not None:
        pub.seat_plan_image, pub.seat_plan_image_type = plan
        pub.seat_plan_image_updated = bk.utcnow()
    elif form.get("remove_seat_plan_image") == "1":
        pub.seat_plan_image = None
        pub.seat_plan_image_type = None
        pub.seat_plan_image_updated = None
    pub.booking_mode = mode
    pub.table_price_cents = price
    pub.pub_share_percent = share
    pub.booking_note = values["booking_note"] or None
    db.commit()
    return RedirectResponse(url=f"/quizmaster/pubs/{pub.id}/bookings?msg=saved", status_code=303)


def _pub_booking(db: Session, pub: Pub, booking_id: int) -> Optional[TableBooking]:
    booking = db.get(TableBooking, booking_id)
    if booking is None or booking.table is None or booking.table.pub_id != pub.id:
        return None
    return booking


def _audit_booking(db: Session, user, action: str, pub: Pub, booking: TableBooking, changes: dict) -> None:
    """Admin audit entry for a money action on a table booking (no guest contact data)."""
    admin_audit.audit(db, user, action, booking,
                      {**changes, "pub_id": pub.id, "event_id": booking.event_id,
                       "amount_cents": booking.amount_cents, "pub_share_cents": booking.pub_share_cents},
                      label=f"{pub.name} #{booking.id}")


@manage_router.post("/{pub_id}/bookings/{booking_id}/cancel")
async def manage_cancel(request: Request, pub_id: int, booking_id: int, db: Session = Depends(get_db)):
    user, pub, redirect = _manage_access(request, db, pub_id)
    if redirect:
        return redirect
    form = await request.form()
    booking = _pub_booking(db, pub, booking_id)
    # Bought tables are only released by an admin (they become "refund due"), and not
    # after the pub's share was paid out.
    allowed = booking is not None and booking.status in bk.HOLDING and (
        booking.status != bk.PAID or (user.is_admin and booking.paid_out_at is None)) and can_edit_showcase(
        db, user, pub)
    if csrf_valid(request, form.get("csrf_token")) and allowed:
        if booking.status == bk.PAID:  # admin only: the money is due back
            _audit_booking(db, user, admin_audit.CANCEL, pub, booking, {"status": [bk.PAID, bk.REFUND_DUE]})
        await run_in_threadpool(bk.cancel_booking, db, booking)
        return RedirectResponse(url=f"/quizmaster/pubs/{pub.id}/bookings?msg=cancelled", status_code=303)
    return RedirectResponse(url=f"/quizmaster/pubs/{pub.id}/bookings", status_code=303)


@manage_router.post("/{pub_id}/bookings/{booking_id}/paid-out")
async def manage_paid_out(request: Request, pub_id: int, booking_id: int, db: Session = Depends(get_db)):
    user, pub, redirect = _manage_access(request, db, pub_id)
    if redirect:
        return redirect
    form = await request.form()
    booking = _pub_booking(db, pub, booking_id)
    if (csrf_valid(request, form.get("csrf_token")) and user.is_admin and booking is not None
            and booking.status == bk.PAID and booking.paid_out_at is None):
        booking.paid_out_at = bk.utcnow()
        _audit_booking(db, user, admin_audit.PAID_OUT, pub, booking, {"paid_out_at": [None, booking.paid_out_at]})
        db.commit()
        return RedirectResponse(url=f"/quizmaster/pubs/{pub.id}/bookings?msg=paid_out", status_code=303)
    return RedirectResponse(url=f"/quizmaster/pubs/{pub.id}/bookings", status_code=303)


@manage_router.post("/{pub_id}/bookings/{booking_id}/refunded")
async def manage_refunded(request: Request, pub_id: int, booking_id: int, db: Session = Depends(get_db)):
    """Admin: the money of a cancelled or conflicting paid table went back in Stripe."""
    user, pub, redirect = _manage_access(request, db, pub_id)
    if redirect:
        return redirect
    form = await request.form()
    booking = _pub_booking(db, pub, booking_id)
    if (csrf_valid(request, form.get("csrf_token")) and user.is_admin and booking is not None
            and booking.status in (bk.REFUND_DUE, bk.CONFLICT)):
        status_before = booking.status
        booking.status = bk.REFUNDED
        _audit_booking(db, user, admin_audit.REFUND, pub, booking, {"status": [status_before, bk.REFUNDED]})
        db.commit()
        return RedirectResponse(url=f"/quizmaster/pubs/{pub.id}/bookings?msg=refunded", status_code=303)
    return RedirectResponse(url=f"/quizmaster/pubs/{pub.id}/bookings", status_code=303)
