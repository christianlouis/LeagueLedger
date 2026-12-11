#!/usr/bin/env python3
"""Table booking: three levels per pub, seat plan, reservation, Stripe tickets, payout."""
import hashlib
import hmac
import json
import time
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from test_pub_showcase import NEXT_WEEK, add_night, app_factory, csrf, login, rover  # noqa: F401

from app import bookings as bk
from app.models import AdminAudit, PubTable, TableBooking
from app.quiz_results import STATUS_PLANNED
from app.views import bookings as booking_views


@pytest.fixture()
def client(app_factory):
    app = app_factory()
    app.include_router(booking_views.router, prefix="/pubs")
    app.include_router(booking_views.guest_router, prefix="/bookings")
    app.include_router(booking_views.webhook_router, prefix="/api/stripe")
    app.include_router(booking_views.manage_router, prefix="/quizmaster/pubs")
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def mails(monkeypatch):
    sent = []

    async def fake_send(email_to, subject, html_content, background_tasks, plain_text_content=None):
        sent.append({"to": email_to, "subject": subject, "html": html_content})
        return True

    monkeypatch.setattr(booking_views, "send_email", fake_send)
    booking_views.booking_limiter.reset()
    return sent


@pytest.fixture(autouse=True)
def no_real_stripe(monkeypatch):
    """Never call api.stripe.com from tests; single tests fake the answers."""
    monkeypatch.setattr(bk, "fetch_checkout", lambda session_id: None)
    monkeypatch.setattr(bk, "expire_checkout", lambda session_id: False)


@pytest.fixture()
def stripe_env(monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_dummy")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_test")


def seat_plan(db_session, pub, mode="reserve", price=None, share=None):
    pub.booking_mode = mode
    pub.table_price_cents = price
    pub.pub_share_percent = share
    pub.tables = [PubTable(label="Table 1", seats=6, position=0), PubTable(label="Window", seats=4, position=1)]
    db_session.commit()
    return pub.tables


def form(client, path, **fields):
    page = client.get(path)
    assert page.status_code == 200, page.text
    return client.post(path, data={"csrf_token": csrf(page.text), **fields}, follow_redirects=False)


# --------------------------------------------------------------------------- #
# Pure helpers
# --------------------------------------------------------------------------- #

def test_parse_tables_prices_and_shares():
    specs = bk.parse_tables("Table 1: 6\n\n  Window :4\nBig table by the bar: 10")
    assert [(s.label, s.seats) for s in specs] == [("Table 1", 6), ("Window", 4), ("Big table by the bar", 10)]
    for bad in ("Table 1", "Table: x", "Table: 0", "Table: 31", ": 4"):
        with pytest.raises(bk.BookingError):
            bk.parse_tables(bad)
    with pytest.raises(bk.BookingError, match="duplicate_table"):
        bk.parse_tables("A: 4\na: 6")
    assert bk.parse_price("49") == 4900 and bk.parse_price("49,9") == 4990 and bk.parse_price("12.05") == 1205
    assert bk.parse_price("") is None
    for bad in ("0", "abc", "10001", "1,234"):
        with pytest.raises(bk.BookingError):
            bk.parse_price(bad)
    assert bk.format_price(4990) == "49,90"
    assert bk.parse_share("70 %") == 70
    with pytest.raises(bk.BookingError):
        bk.parse_share("101")
    assert bk.share_cents(4990, 70) == 3493 and bk.share_cents(4990, None) == 0


def test_stripe_signature_check():
    payload = b'{"id":"evt_1"}'
    now = int(time.time())
    sig = hmac.new(b"whsec_test", f"{now}.".encode() + payload, hashlib.sha256).hexdigest()
    assert bk.verify_signature(payload, f"t={now},v1={sig}", "whsec_test")
    assert bk.verify_signature(payload, f"t={now},v1=deadbeef,v1={sig}", "whsec_test")
    assert not bk.verify_signature(payload + b" ", f"t={now},v1={sig}", "whsec_test")
    assert not bk.verify_signature(payload, f"t={now},v1={sig}", "other")
    assert not bk.verify_signature(payload, f"t={now - 1000},v1={sig}", "whsec_test")
    assert not bk.verify_signature(payload, None, "whsec_test")


def test_tickets_need_stripe_and_price(db_session, rover, monkeypatch):
    pub = rover["pub"]
    seat_plan(db_session, pub, mode="tickets", price=4990)
    monkeypatch.delenv("STRIPE_SECRET_KEY", raising=False)
    assert bk.effective_mode(pub) == "none"
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "wh")
    assert bk.effective_mode(pub) == "tickets"
    pub.table_price_cents = None
    assert bk.effective_mode(pub) == "none"
    pub.booking_mode = "reserve"
    for table in pub.tables:
        table.is_active = False
    assert bk.effective_mode(pub) == "none"


# --------------------------------------------------------------------------- #
# Showcase + free reservation
# --------------------------------------------------------------------------- #

def test_no_booking_mode_shows_first_come_first_served(client, db_session, rover):
    rover["pub"].booking_note = "Be early!"
    db_session.commit()
    night = add_night(db_session, rover["league"], NEXT_WEEK, status=STATUS_PLANNED)
    text = client.get("/pubs/irish-rover").text
    assert "Keine Reservierung" in text and "Be early!" in text
    assert f"/book/{night.id}" not in text
    assert client.post(f"/pubs/irish-rover/book/{night.id}", data={}).status_code == 403  # no csrf


def test_reservation_flow_with_mail_and_guest_cancel(client, db_session, rover, mails):
    tables = seat_plan(db_session, rover["pub"])
    night = add_night(db_session, rover["league"], NEXT_WEEK, status=STATUS_PLANNED)
    assert f"/pubs/irish-rover/book/{night.id}" in client.get("/pubs/irish-rover").text

    path = f"/pubs/irish-rover/book/{night.id}"
    response = form(client, path, table_id=str(tables[0].id), team_name="Quizzly Bears", persons="5",
                    contact_name="Anna", email="anna@example.com", privacy="1")
    assert response.status_code == 303
    status_path = response.headers["location"]
    assert status_path.startswith("/bookings/")
    booking = db_session.query(TableBooking).one()
    assert booking.status == "reserved" and booking.slot == f"{night.id}:{tables[0].id}"
    assert len(mails) == 1 and mails[0]["to"] == "anna@example.com" and "Quizzly Bears" in mails[0]["html"]
    token = status_path.split("/")[2].split("?")[0]
    assert f"/bookings/{token}" in mails[0]["html"]

    # The table is gone for the next team, the other one is still free.
    page = client.get(path).text
    assert "gebucht" in page
    again = form(client, path, table_id=str(tables[0].id), team_name="Pub Fiction", persons="4",
                 contact_name="Ben", email="ben@example.com", privacy="1")
    assert again.status_code == 409
    too_many = form(client, path, table_id=str(tables[1].id), team_name="Pub Fiction", persons="5",
                    contact_name="Ben", email="ben@example.com", privacy="1")
    assert too_many.status_code == 400

    status = client.get(f"/bookings/{token}")
    assert status.status_code == 200 and "Quizzly Bears" in status.text
    cancel = client.post(f"/bookings/{token}/cancel", data={"csrf_token": csrf(status.text)},
                         follow_redirects=False)
    assert cancel.status_code == 303
    db_session.expire_all()
    booking = db_session.query(TableBooking).one()
    assert booking.status == "cancelled" and booking.slot is None
    # Free again
    ok = form(client, path, table_id=str(tables[0].id), team_name="Pub Fiction", persons="4",
              contact_name="Ben", email="ben@example.com", privacy="1")
    assert ok.status_code == 303


def test_privacy_consent_and_closed_nights(client, db_session, rover, mails):
    tables = seat_plan(db_session, rover["pub"])
    night = add_night(db_session, rover["league"], NEXT_WEEK, status=STATUS_PLANNED)
    path = f"/pubs/irish-rover/book/{night.id}"
    response = form(client, path, table_id=str(tables[0].id), team_name="A", persons="2", contact_name="A",
                    email="a@example.com")
    assert response.status_code == 400 and not db_session.query(TableBooking).count()
    # Unknown night / other pub's night: 404
    assert client.get("/pubs/irish-rover/book/999").status_code == 404
    other = add_night(db_session, rover["league"], NEXT_WEEK, status=STATUS_PLANNED, location="Elsewhere")
    assert client.get(f"/pubs/irish-rover/book/{other.id}").status_code == 404


def test_contacts_are_purged_after_the_night(db_session, rover):
    tables = seat_plan(db_session, rover["pub"])
    old = add_night(db_session, rover["league"], datetime.now() - timedelta(days=40))
    db_session.add(TableBooking(event_id=old.id, pub_table_id=tables[0].id, status="paid", team_name="T",
                                contact_name="Anna", email="anna@example.com", persons=4, amount_cents=4990,
                                pub_share_cents=3493, token_hash="x" * 64))
    db_session.commit()
    assert bk.purge_contacts(db_session) == 1
    booking = db_session.query(TableBooking).one()
    assert booking.email is None and booking.contact_name is None and booking.amount_cents == 4990


# --------------------------------------------------------------------------- #
# Tickets via Stripe
# --------------------------------------------------------------------------- #

def signed(payload: dict, secret="whsec_test"):
    body = json.dumps(payload).encode()
    now = int(time.time())
    sig = hmac.new(secret.encode(), f"{now}.".encode() + body, hashlib.sha256).hexdigest()
    return body, {"stripe-signature": f"t={now},v1={sig}", "content-type": "application/json"}


def test_ticket_flow_hold_webhook_and_payout(client, db_session, rover, mails, stripe_env, monkeypatch):
    tables = seat_plan(db_session, rover["pub"], mode="tickets", price=4990, share=70)
    night = add_night(db_session, rover["league"], NEXT_WEEK, status=STATUS_PLANNED)
    calls = []

    def fake_checkout(booking, pub, event, table, *, success_url, cancel_url, lang):
        calls.append({"amount": booking.amount_cents, "success": success_url})
        return "cs_test_123", "https://checkout.stripe.com/c/pay/cs_test_123"

    monkeypatch.setattr(bk, "create_checkout", fake_checkout)
    assert "Tisch kaufen" in client.get("/pubs/irish-rover").text
    path = f"/pubs/irish-rover/book/{night.id}"
    response = form(client, path, table_id=str(tables[0].id), team_name="Quizzly Bears", persons="6",
                    contact_name="Anna", email="anna@example.com", privacy="1")
    assert response.status_code == 303
    assert response.headers["location"] == "https://checkout.stripe.com/c/pay/cs_test_123"
    assert calls[0]["amount"] == 4990 and "?paid=1" in calls[0]["success"]
    booking = db_session.query(TableBooking).one()
    assert booking.status == "pending" and booking.pub_share_cents == 3493 and booking.hold_until is not None
    assert not mails  # mail only once paid

    # Forged webhook is refused
    body, headers = signed({"type": "checkout.session.completed"}, secret="wrong")
    assert client.post("/api/stripe/webhook", content=body, headers=headers).status_code == 400

    event = {"type": "checkout.session.completed",
             "data": {"object": {"object": "checkout.session", "id": "cs_test_123", "payment_status": "paid"}}}
    body, headers = signed(event)
    assert client.post("/api/stripe/webhook", content=body, headers=headers).status_code == 200
    db_session.expire_all()
    booking = db_session.query(TableBooking).one()
    assert booking.status == "paid" and booking.paid_at is not None
    assert len(mails) == 1 and "49,90" in mails[0]["html"]
    # Replayed event: no second mail
    body, headers = signed(event)
    client.post("/api/stripe/webhook", content=body, headers=headers)
    assert len(mails) == 1

    # Publican sees the booking and the open payout; cannot cancel a paid table or mark payouts.
    login(client, rover["ralf"])
    page = client.get(f"/quizmaster/pubs/{rover['pub'].id}/bookings")
    assert page.status_code == 200
    assert "Quizzly Bears" in page.text and "34,93 €" in page.text
    token = csrf(page.text)
    client.post(f"/quizmaster/pubs/{rover['pub'].id}/bookings/{booking.id}/cancel", data={"csrf_token": token})
    client.post(f"/quizmaster/pubs/{rover['pub'].id}/bookings/{booking.id}/paid-out", data={"csrf_token": token})
    db_session.expire_all()
    booking = db_session.query(TableBooking).one()
    assert booking.status == "paid" and booking.paid_out_at is None

    login(client, rover["admin"])
    page = client.get(f"/quizmaster/pubs/{rover['pub'].id}/bookings")
    client.post(f"/quizmaster/pubs/{rover['pub'].id}/bookings/{booking.id}/paid-out",
                data={"csrf_token": csrf(page.text)})
    db_session.expire_all()
    assert db_session.query(TableBooking).one().paid_out_at is not None
    # Admin audit log (#64): the payout, without the guest's contact data
    (entry,) = db_session.query(AdminAudit).filter_by(action="paid_out").all()
    assert entry.user_id == rover["admin"].id and entry.target_model == "table_bookings"
    assert entry.target_id == booking.id and entry.changes["paid_out_at"][0] is None
    assert entry.changes["amount_cents"] == 4990 and "@" not in str(entry.changes)


def test_expired_checkout_releases_the_table(client, db_session, rover, mails, stripe_env, monkeypatch):
    tables = seat_plan(db_session, rover["pub"], mode="tickets", price=4990)
    night = add_night(db_session, rover["league"], NEXT_WEEK, status=STATUS_PLANNED)
    monkeypatch.setattr(bk, "create_checkout", lambda *a, **k: ("cs_exp", "https://checkout.stripe.com/x"))
    form(client, f"/pubs/irish-rover/book/{night.id}", table_id=str(tables[0].id), team_name="T", persons="2",
         contact_name="A", email="a@example.com", privacy="1")
    body, headers = signed({"type": "checkout.session.expired",
                            "data": {"object": {"object": "checkout.session", "id": "cs_exp"}}})
    client.post("/api/stripe/webhook", content=body, headers=headers)
    db_session.expire_all()
    booking = db_session.query(TableBooking).one()
    assert booking.status == "expired" and booking.slot is None

    # A hold that ran out without any webhook is released on the next page view.
    booking.status, booking.slot = "pending", f"{night.id}:{tables[1].id}"
    booking.hold_until = datetime.utcnow() - timedelta(minutes=1)
    booking.pub_table_id = tables[1].id
    db_session.commit()
    client.get(f"/pubs/irish-rover/book/{night.id}")
    db_session.expire_all()
    assert db_session.query(TableBooking).one().status == "expired"


def test_payment_after_table_was_taken_is_a_conflict(db_session, rover):
    tables = seat_plan(db_session, rover["pub"], mode="tickets", price=4990)
    night = add_night(db_session, rover["league"], NEXT_WEEK, status=STATUS_PLANNED)
    late = TableBooking(event_id=night.id, pub_table_id=tables[0].id, slot=None, status="expired", team_name="Late",
                        persons=2, amount_cents=4990, token_hash="a" * 64, stripe_session_id="cs_late")
    winner = TableBooking(event_id=night.id, pub_table_id=tables[0].id, slot=f"{night.id}:{tables[0].id}",
                          status="reserved", team_name="Winner", persons=2, token_hash="b" * 64)
    db_session.add_all([late, winner])
    db_session.commit()
    bk.handle_stripe_event(db_session, {"type": "checkout.session.completed", "data": {"object": {
        "object": "checkout.session", "id": "cs_late", "payment_status": "paid"}}})
    db_session.expire_all()
    assert db_session.get(TableBooking, late.id).status == "conflict"
    assert db_session.get(TableBooking, winner.id).status == "reserved"


# --------------------------------------------------------------------------- #
# Settings
# --------------------------------------------------------------------------- #

def test_settings_publican_vs_admin(client, db_session, rover, monkeypatch):
    pub = rover["pub"]
    pub.pub_share_percent = 50
    db_session.commit()
    login(client, rover["ralf"])
    path = f"/quizmaster/pubs/{pub.id}/bookings"
    response = form(client, path, booking_mode="reserve", tables="Table 1: 6\nWindow: 4", table_price="",
                    pub_share_percent="100", booking_note="Held until 18:45")
    assert response.status_code == 303
    db_session.expire_all()
    assert pub.booking_mode == "reserve" and [t.label for t in pub.tables] == ["Table 1", "Window"]
    assert pub.pub_share_percent == 50  # publicans cannot change the share
    first_id = pub.tables[0].id

    # Removing a table deactivates it; renaming keeps the id of a matching label.
    form(client, path, booking_mode="reserve", tables="table 1: 8", table_price="")
    db_session.expire_all()
    by_label = {t.label: t for t in pub.tables}
    assert by_label["table 1"].id == first_id and by_label["table 1"].seats == 8
    assert by_label["Window"].is_active is False

    # Tickets without Stripe are refused
    monkeypatch.delenv("STRIPE_SECRET_KEY", raising=False)
    refused = form(client, path, booking_mode="tickets", tables="Table 1: 6", table_price="49")
    assert refused.status_code == 400

    # Quizmasters see bookings but no settings form
    login(client, rover["dirk"])
    page = client.get(path)
    assert page.status_code == 200 and 'name="booking_mode"' not in page.text
    login(client, rover["bob"])
    assert client.get(path, follow_redirects=False).status_code == 303

    login(client, rover["admin"])
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "wh")
    form(client, path, booking_mode="tickets", tables="Table 1: 6", table_price="49,90", pub_share_percent="70")
    db_session.expire_all()
    assert (pub.booking_mode, pub.table_price_cents, pub.pub_share_percent) == ("tickets", 4990, 70)


def test_returning_from_stripe_without_paying_frees_the_table(client, db_session, rover, mails, stripe_env,
                                                               monkeypatch):
    tables = seat_plan(db_session, rover["pub"], mode="tickets", price=4990)
    night = add_night(db_session, rover["league"], NEXT_WEEK, status=STATUS_PLANNED)
    seen = {}

    def fake_checkout(booking, pub, event, table, *, success_url, cancel_url, lang):
        seen["cancel"] = cancel_url
        return "cs_abort", "https://checkout.stripe.com/x"

    monkeypatch.setattr(bk, "create_checkout", fake_checkout)
    expired = []
    monkeypatch.setattr(bk, "expire_checkout", lambda session_id: expired.append(session_id) or True)
    form(client, f"/pubs/irish-rover/book/{night.id}", table_id=str(tables[0].id), team_name="T", persons="2",
         contact_name="A", email="a@example.com", privacy="1")
    path = seen["cancel"].split("testserver", 1)[-1] if "testserver" in seen["cancel"] else \
        "/bookings/" + seen["cancel"].split("/bookings/", 1)[1]
    page = client.get(path)
    assert page.status_code == 200 and "wieder frei" in page.text
    db_session.expire_all()
    booking = db_session.query(TableBooking).one()
    assert booking.status == "expired" and booking.slot is None
    assert expired == ["cs_abort"]


def test_replayed_payment_after_cancel_flags_refund_not_revival(db_session, rover, monkeypatch):
    monkeypatch.setattr(bk, "expire_checkout", lambda session_id: True)
    tables = seat_plan(db_session, rover["pub"], mode="tickets", price=4990)
    night = add_night(db_session, rover["league"], NEXT_WEEK, status=STATUS_PLANNED)
    booking = TableBooking(event_id=night.id, pub_table_id=tables[0].id, slot=f"{night.id}:{tables[0].id}",
                           status="pending", team_name="T", persons=2, amount_cents=4990, token_hash="c" * 64,
                           stripe_session_id="cs_1", email="t@example.com")
    db_session.add(booking)
    db_session.commit()
    paid = {"type": "checkout.session.completed", "data": {"object": {
        "object": "checkout.session", "id": "cs_1", "payment_status": "paid"}}}
    assert bk.handle_stripe_event(db_session, paid) is not None
    assert bk.handle_stripe_event(db_session, paid) is None  # replay: no second mail
    booking = db_session.get(TableBooking, booking.id)
    bk.cancel_booking(db_session, booking)
    assert booking.status == "refund_due" and booking.slot is None
    assert bk.handle_stripe_event(db_session, paid) is None
    db_session.expire_all()
    assert db_session.get(TableBooking, booking.id).status == "refund_due"
    assert bk.payout_summary(db_session, [t.id for t in tables])["refunds"] == 1


def test_unsaved_session_id_is_matched_by_reference(db_session, rover):
    tables = seat_plan(db_session, rover["pub"], mode="tickets", price=4990)
    night = add_night(db_session, rover["league"], NEXT_WEEK, status=STATUS_PLANNED)
    booking = TableBooking(event_id=night.id, pub_table_id=tables[0].id, slot=f"{night.id}:{tables[0].id}",
                           status="pending", team_name="T", persons=2, amount_cents=4990, token_hash="d" * 64)
    db_session.add(booking)
    db_session.commit()
    obj = {"object": "checkout.session", "id": "cs_lost", "payment_status": "paid",
           "client_reference_id": str(booking.id), "amount_total": 100, "currency": "eur"}
    assert bk.handle_stripe_event(db_session, {"type": "checkout.session.completed", "data": {"object": obj}}) is None
    obj["amount_total"] = 4990
    assert bk.handle_stripe_event(db_session, {"type": "checkout.session.completed", "data": {"object": obj}})
    assert db_session.get(TableBooking, booking.id).status == "paid"


def test_one_table_per_email_and_night(client, db_session, rover, mails):
    tables = seat_plan(db_session, rover["pub"])
    night = add_night(db_session, rover["league"], NEXT_WEEK, status=STATUS_PLANNED)
    path = f"/pubs/irish-rover/book/{night.id}"
    assert form(client, path, table_id=str(tables[0].id), team_name="A", persons="2", contact_name="A",
                email="a@example.com", privacy="1").status_code == 303
    second = form(client, path, table_id=str(tables[1].id), team_name="B", persons="2", contact_name="A",
                  email="a@example.com", privacy="1")
    assert second.status_code == 400 and "schon ein Tisch" in second.text


def test_booked_nights_cannot_be_cancelled_or_moved(db_session, rover):
    from datetime import time as dtime

    from app.schedule import ScheduleError, cancel_night, move_night
    tables = seat_plan(db_session, rover["pub"])
    night = add_night(db_session, rover["league"], NEXT_WEEK, status=STATUS_PLANNED)
    db_session.add(TableBooking(event_id=night.id, pub_table_id=tables[0].id, slot=f"{night.id}:{tables[0].id}",
                                status="reserved", team_name="T", persons=2, token_hash="e" * 64))
    db_session.commit()
    with pytest.raises(ScheduleError, match="has_bookings"):
        cancel_night(db_session, night)
    with pytest.raises(ScheduleError, match="has_bookings"):
        move_night(db_session, night, (NEXT_WEEK + timedelta(days=1)).date(), dtime(19))
    move_night(db_session, night, NEXT_WEEK.date(), dtime(20))  # same day, other time: fine


# --------------------------------------------------------------------------- #
# Without webhook: LeagueLedger asks Stripe itself
# --------------------------------------------------------------------------- #

def test_tickets_work_without_webhook_secret(client, db_session, rover, mails, monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_dummy")
    monkeypatch.delenv("STRIPE_WEBHOOK_SECRET", raising=False)
    tables = seat_plan(db_session, rover["pub"], mode="tickets", price=4990, share=70)
    night = add_night(db_session, rover["league"], NEXT_WEEK, status=STATUS_PLANNED)
    assert bk.effective_mode(rover["pub"]) == "tickets"
    seen = {}

    def fake_checkout(booking, pub, event, table, *, success_url, cancel_url, lang):
        seen["success"] = success_url
        return "cs_poll", "https://checkout.stripe.com/x"

    monkeypatch.setattr(bk, "create_checkout", fake_checkout)
    stripe = {"id": "cs_poll", "object": "checkout.session", "status": "open", "payment_status": "unpaid"}
    monkeypatch.setattr(bk, "fetch_checkout", lambda session_id: dict(stripe) if session_id == "cs_poll" else None)
    form(client, f"/pubs/irish-rover/book/{night.id}", table_id=str(tables[0].id), team_name="Pollers",
         persons="4", contact_name="P", email="p@example.com", privacy="1")
    status_path = seen["success"].split("://", 1)[-1].split("/", 1)[1]

    # Still open at Stripe: stays pending, no mail
    client.get("/" + status_path)
    db_session.expire_all()
    assert db_session.query(TableBooking).one().status == "pending" and not mails

    # Paid: the return page confirms it and sends exactly one mail
    stripe.update(status="complete", payment_status="paid")
    page = client.get("/" + status_path)
    assert page.status_code == 200
    db_session.expire_all()
    assert db_session.query(TableBooking).one().status == "paid"
    assert len(mails) == 1
    client.get("/" + status_path)
    assert len(mails) == 1
    # The webhook endpoint stays closed without its secret
    assert client.post("/api/stripe/webhook", content=b"{}", headers={"stripe-signature": "t=1,v1=x"}).status_code == 400


def test_background_sync_confirms_late_payments_and_expiry(db_session, rover, monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_dummy")
    monkeypatch.delenv("STRIPE_WEBHOOK_SECRET", raising=False)
    tables = seat_plan(db_session, rover["pub"], mode="tickets", price=4990)
    night = add_night(db_session, rover["league"], NEXT_WEEK, status=STATUS_PLANNED)
    paid = TableBooking(event_id=night.id, pub_table_id=tables[0].id, slot=f"{night.id}:{tables[0].id}",
                        status="pending", team_name="A", persons=2, email="a@example.com", token_hash="h1",
                        amount_cents=4990, stripe_session_id="cs_paid",
                        hold_until=datetime.utcnow() + timedelta(minutes=30))
    gone = TableBooking(event_id=night.id, pub_table_id=tables[1].id, slot=f"{night.id}:{tables[1].id}",
                        status="pending", team_name="B", persons=2, email="b@example.com", token_hash="h2",
                        amount_cents=4990, stripe_session_id="cs_gone",
                        hold_until=datetime.utcnow() + timedelta(minutes=30))
    db_session.add_all([paid, gone])
    db_session.commit()
    answers = {"cs_paid": {"id": "cs_paid", "status": "complete", "payment_status": "paid"},
               "cs_gone": {"id": "cs_gone", "status": "expired", "payment_status": "unpaid"}}
    monkeypatch.setattr(bk, "fetch_checkout", lambda session_id: dict(answers[session_id]))
    assert bk.housekeeping(db_session) == []  # page views never call Stripe
    assert bk.housekeeping(db_session, ask_stripe=True) == [paid.id]
    db_session.expire_all()
    assert db_session.get(TableBooking, paid.id).status == "paid"
    assert db_session.get(TableBooking, gone.id).status == "expired"
    assert db_session.get(TableBooking, gone.id).slot is None
    # Nothing left to confirm: a second round finds nothing new
    assert bk.housekeeping(db_session, ask_stripe=True) == []


# --------------------------------------------------------------------------- #
# Seat plan picture
# --------------------------------------------------------------------------- #

def _picture(fmt="PNG", mode="RGB", size=(2400, 1200)):
    import io

    from PIL import Image
    out = io.BytesIO()
    Image.new(mode, size, (200, 30, 30) if mode == "RGB" else (200, 30, 30, 120)).save(out, format=fmt)
    return out.getvalue()


def test_seat_plan_picture_upload_shows_above_table_choice(client, db_session, rover, mails):
    pub = rover["pub"]
    seat_plan(db_session, pub, mode="reserve")
    night = add_night(db_session, rover["league"], NEXT_WEEK, status=STATUS_PLANNED)
    path = f"/quizmaster/pubs/{pub.id}/bookings"
    assert client.get("/pubs/irish-rover/seat-plan").status_code == 404
    assert "seat-plan?v=" not in client.get(f"/pubs/irish-rover/book/{night.id}").text

    login(client, rover["ralf"])  # the publican may upload it
    page = client.get(path)
    fields = {"csrf_token": csrf(page.text), "booking_mode": "reserve", "tables": "Table 1: 6\nWindow: 4"}
    bad = client.post(path, data=fields, files={"seat_plan_image": ("plan.png", b"not an image", "image/png")})
    assert bad.status_code == 400
    response = client.post(path, data=fields, files={"seat_plan_image": ("plan.jpg", _picture("JPEG"), "image/jpeg")},
                           follow_redirects=False)
    assert response.status_code == 303
    db_session.expire_all()
    assert pub.seat_plan_image_type == "image/jpeg"

    image = client.get("/pubs/irish-rover/seat-plan")
    assert image.status_code == 200 and image.headers["content-type"] == "image/jpeg"
    import io

    from PIL import Image
    with Image.open(io.BytesIO(image.content)) as shown:
        assert max(shown.size) == 1600  # shrunk
    booking_page = client.get(f"/pubs/irish-rover/book/{night.id}").text
    assert booking_page.index("seat-plan?v=") < booking_page.index('name="table_id"')

    # Saving again without a file keeps it; a transparent PNG stays PNG; removing works.
    page = client.get(path)
    fields["csrf_token"] = csrf(page.text)
    client.post(path, data=fields)
    db_session.expire_all()
    assert pub.seat_plan_image_type == "image/jpeg"
    client.post(path, data=fields, files={"seat_plan_image": ("p.png", _picture("PNG", "RGBA", (300, 200)), "image/png")})
    db_session.expire_all()
    assert pub.seat_plan_image_type == "image/png"
    client.post(path, data={**fields, "remove_seat_plan_image": "1"})
    db_session.expire_all()
    assert pub.seat_plan_image_type is None and pub.seat_plan_image is None
    assert client.get("/pubs/irish-rover/seat-plan").status_code == 404


def test_admin_cancel_of_paid_table_and_refund_are_audited(client, db_session, rover):
    tables = seat_plan(db_session, rover["pub"], mode="tickets", price=4990)
    night = add_night(db_session, rover["league"], NEXT_WEEK, status=STATUS_PLANNED)
    booking = TableBooking(event_id=night.id, pub_table_id=tables[0].id, slot=f"{night.id}:{tables[0].id}",
                           status="paid", team_name="T", persons=2, amount_cents=4990, token_hash="d" * 64,
                           contact_name="Anna", email="anna@example.com")
    db_session.add(booking)
    db_session.commit()
    login(client, rover["admin"])
    url = f"/quizmaster/pubs/{rover['pub'].id}/bookings"
    token = csrf(client.get(url).text)
    client.post(f"{url}/{booking.id}/cancel", data={"csrf_token": token})
    client.post(f"{url}/{booking.id}/refunded", data={"csrf_token": token})
    db_session.expire_all()
    assert db_session.get(TableBooking, booking.id).status == "refunded"
    cancel = db_session.query(AdminAudit).filter_by(action="cancel").one()
    refund = db_session.query(AdminAudit).filter_by(action="refund").one()
    assert cancel.changes["status"] == ["paid", "refund_due"]
    assert refund.changes["status"] == ["refund_due", "refunded"]
    assert refund.user_id == rover["admin"].id and refund.target_id == booking.id
    logged = f"{cancel.changes} {refund.changes} {cancel.target_label} {refund.target_label}"
    assert "Anna" not in logged and "anna@" not in logged
