#!/usr/bin/env python3
"""Outgoing results webhooks (#231): URL checks, signing, outbox, retries."""
import json
from datetime import datetime, timedelta

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import outgoing_webhooks as hooks
from app.models import Base, Event, EventResult, League, Pub, PubWebhook, Team, WebhookDelivery
from app.quiz_results import compute_signature, verify_signature

PUBLIC_IP = "93.184.216.34"


@pytest.fixture()
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


@pytest.fixture(autouse=True)
def public_dns(monkeypatch):
    monkeypatch.setattr(hooks, "resolve_host", lambda host, port: [PUBLIC_IP])


@pytest.fixture()
def night(db):
    pub = Pub(name="Irish Rover", slug="irish-rover")
    db.add(pub)
    db.flush()
    league = League(name="Rover League", slug="rover", is_active=True, pub_id=pub.id)
    db.add(league)
    db.flush()
    one, two = Team(name="Quizzly Bears", league_id=league.id), Team(name="Trivia Newton John", league_id=league.id)
    db.add_all([one, two])
    db.flush()
    event = Event(name="Pub Quiz", league_id=league.id, location="irish  rover", event_date=datetime(2026, 11, 27, 20),
                  source="manual", status="published")
    db.add(event)
    db.flush()
    db.add_all([EventResult(event_id=event.id, team_id=one.id, points=48.5),
                EventResult(event_id=event.id, team_id=two.id, points=45)])
    hook = PubWebhook(pub_id=pub.id, url="https://hooks.example.com/ll", secret_salt=hooks.new_salt())
    db.add(hook)
    db.commit()
    return event, hook


# --------------------------------------------------------------------------- #
# URL checks
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("url, expected", [
    ("https://Hooks.Example.com/path?x=1#frag", "https://hooks.example.com/path?x=1"),
    ("https://hooks.example.com", "https://hooks.example.com/"),
    ("https://hooks.example.com:8443/in", "https://hooks.example.com:8443/in"),
    ("https://bücher.example/x", "https://xn--bcher-kva.example/x"),
    (f"https://{PUBLIC_IP}/x", f"https://{PUBLIC_IP}/x"),
])
def test_valid_urls_are_normalised(url, expected):
    assert hooks.validate_url(url) == expected


@pytest.mark.parametrize("url, code", [
    ("", "missing_url"),
    ("http://hooks.example.com/x", "https_required"),
    ("ftp://hooks.example.com/x", "https_required"),
    ("https://user:pw@hooks.example.com/x", "credentials_in_url"),
    ("https://localhost/x", "private_address"),
    ("https://intranet/x", "private_address"),
    ("https://db.default.svc.cluster.local/x", "private_address"),
    ("https://printer.local/x", "private_address"),
    ("https://127.0.0.1/x", "private_address"),
    ("https://10.1.2.3/x", "private_address"),
    ("https://192.168.0.10/x", "private_address"),
    ("https://172.16.5.4/x", "private_address"),
    ("https://169.254.169.254/latest/meta-data", "private_address"),
    ("https://100.64.0.1/x", "private_address"),
    ("https://[::1]/x", "private_address"),
    ("https://[fd00::1]/x", "private_address"),
    ("https://[::ffff:10.0.0.1]/x", "private_address"),
    ("https://0.0.0.0/x", "private_address"),
    ("https://hooks.example.com:99999/x", "invalid_url"),
    ("https://" + "a" * 500 + ".com/", "url_too_long"),
])
def test_unsafe_urls_are_refused(url, code):
    with pytest.raises(hooks.WebhookError) as exc:
        hooks.validate_url(url)
    assert str(exc.value) == code


@pytest.mark.parametrize("addresses", [["10.0.0.7"], [PUBLIC_IP, "127.0.0.1"], ["fe80::1"], ["10.96.0.1"]])
def test_dns_answers_must_all_be_public(monkeypatch, addresses):
    monkeypatch.setattr(hooks, "resolve_host", lambda host, port: addresses)
    with pytest.raises(hooks.WebhookError) as exc:
        hooks.public_addresses("https://rebind.example.com/x")
    assert str(exc.value) == "private_address"


def test_unresolvable_host(monkeypatch):
    def fail(host, port):
        raise OSError("no such host")

    monkeypatch.setattr(hooks, "resolve_host", fail)
    with pytest.raises(hooks.WebhookError) as exc:
        hooks.public_addresses("https://nowhere.example.com/x")
    assert str(exc.value) == "unresolvable_host"


def test_send_connects_to_the_checked_address_with_sni_and_no_redirects():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["host"] = request.headers["host"]
        seen["sni"] = request.extensions.get("sni_hostname")
        seen["body"] = request.content
        return httpx.Response(302, headers={"Location": "https://10.0.0.1/"})

    status = hooks.send_http("https://hooks.example.com/in?x=1", {"X-Test": "1"}, b"{}",
                             transport=httpx.MockTransport(handler))
    assert status == 302  # not followed
    assert seen == {"url": f"https://{PUBLIC_IP}/in?x=1", "host": "hooks.example.com",
                    "sni": "hooks.example.com", "body": b"{}"}


def test_send_refuses_a_host_that_now_resolves_privately(monkeypatch):
    monkeypatch.setattr(hooks, "resolve_host", lambda host, port: ["192.168.1.1"])

    def handler(request):  # pragma: no cover - must not be reached
        raise AssertionError("connected to a private address")

    with pytest.raises(hooks.WebhookError):
        hooks.send_http("https://hooks.example.com/in", {}, b"{}", transport=httpx.MockTransport(handler))


# --------------------------------------------------------------------------- #
# Outbox and delivery
# --------------------------------------------------------------------------- #

def test_published_night_is_queued_signed_and_delivered(db, night):
    event, hook = night
    delivery = hooks.enqueue_night(db, event, previous_status=None)
    db.commit()
    assert delivery.event_type == hooks.EVENT_PUBLISHED
    payload = json.loads(delivery.payload)
    assert payload["type"] == "quiz_night.published" and payload["id"] == delivery.delivery_id
    assert payload["pub"] == {"name": "Irish Rover", "slug": "irish-rover"}
    results = payload["data"]["night"]["results"]
    assert [(row["placement"], row["team"]["name"], row["league_points"]) for row in results] == [
        (1, "Quizzly Bears", 10), (2, "Trivia Newton John", 8)]
    assert payload["data"]["night"]["league"] == {"slug": "rover", "name": "Rover League"}

    sent = []

    def send(url, headers, body):
        sent.append((url, headers, body))
        return 204

    result = hooks.deliver(db, delivery.id, send=send)
    assert result.status == hooks.STATUS_DELIVERED and result.response_status == 204 and result.attempts == 1
    url, headers, body = sent[0]
    assert url == "https://hooks.example.com/ll"
    assert body == delivery.payload.encode()
    assert headers[hooks.EVENT_HEADER] == "quiz_night.published"
    assert headers[hooks.DELIVERY_HEADER] == delivery.delivery_id
    secret = hooks.webhook_secret(hook)
    assert secret.startswith("whsec_")
    assert verify_signature([secret], headers["X-LeagueLedger-Timestamp"], headers["X-LeagueLedger-Signature"],
                            body) is None
    assert headers["X-LeagueLedger-Signature"] == compute_signature(secret, headers["X-LeagueLedger-Timestamp"], body)
    # Delivered once: a second run does nothing.
    assert hooks.deliver(db, delivery.id, send=send) is None and len(sent) == 1


def test_secret_is_not_stored_and_changes_with_the_salt(db, night):
    _event, hook = night
    secret = hooks.webhook_secret(hook)
    assert secret not in (hook.secret_salt, hook.url)
    hook.secret_salt = hooks.new_salt()
    assert hooks.webhook_secret(hook) != secret


def test_update_of_a_published_night_is_an_update_event(db, night):
    event, _hook = night
    assert hooks.enqueue_night(db, event, previous_status="published").event_type == hooks.EVENT_UPDATED
    assert hooks.enqueue_night(db, event, previous_status="draft").event_type == hooks.EVENT_PUBLISHED


@pytest.mark.parametrize("change", ["draft", "trial", "no_hook", "paused", "other_venue", "group_league"])
def test_nothing_is_queued_when_it_should_not_be(db, night, change):
    event, hook = night
    if change == "draft":
        event.status = "draft"
    elif change == "trial":
        event.external_id = "trial:1"
    elif change == "no_hook":
        db.delete(hook)
    elif change == "paused":
        hook.is_active = False
    elif change == "other_venue":
        event.location = "Somewhere Else"
    elif change == "group_league":
        event.league.pub_group_id = 99
    db.flush()
    assert hooks.enqueue_night(db, event, None) is None
    assert db.query(WebhookDelivery).count() == 0


def test_failures_back_off_and_give_up(db, night):
    event, _hook = night
    delivery = hooks.enqueue_night(db, event)
    db.commit()
    now = hooks.utcnow() + timedelta(minutes=1)
    attempts = []
    for attempt in range(1, hooks.MAX_ATTEMPTS + 1):
        result = hooks.deliver(db, delivery.id, now=now, send=lambda *args: 500)
        assert result is not None, attempt
        attempts.append(result.status)
        if result.status == hooks.STATUS_PENDING:
            assert result.next_attempt_at == now + timedelta(seconds=hooks.BACKOFF_SECONDS[attempt - 1])
            assert result.last_error == "http_500"
            # Not due before the backoff has passed.
            assert hooks.deliver(db, delivery.id, now=now, send=lambda *args: 200) is None
            now = result.next_attempt_at
    assert attempts[-1] == hooks.STATUS_FAILED and attempts[:-1] == [hooks.STATUS_PENDING] * (hooks.MAX_ATTEMPTS - 1)
    assert hooks.deliver(db, delivery.id, now=now + timedelta(days=9), send=lambda *args: 200) is None


def test_network_errors_and_unsafe_targets_are_retried_without_leaking_details(db, night, monkeypatch):
    event, _hook = night
    delivery = hooks.enqueue_night(db, event)
    db.commit()

    def boom(*args):
        raise httpx.ConnectError("connection refused to 10.0.0.1")

    result = hooks.deliver(db, delivery.id, send=boom)
    assert result.status == hooks.STATUS_PENDING and result.last_error == "ConnectError"
    monkeypatch.setattr(hooks, "resolve_host", lambda host, port: ["10.0.0.1"])
    result = hooks.deliver(db, delivery.id, now=result.next_attempt_at)
    assert result.last_error == "private_address" and result.response_status is None


def test_a_claimed_delivery_is_not_sent_twice(db, night):
    event, _hook = night
    delivery = hooks.enqueue_night(db, event)
    db.commit()
    now = hooks.utcnow() + timedelta(minutes=1)
    assert hooks.claim(db, delivery.id, now) is True
    assert hooks.claim(db, delivery.id, now + timedelta(seconds=5)) is False
    # A crashed worker's lock expires; then another one may take over.
    assert hooks.claim(db, delivery.id, now + timedelta(seconds=hooks.LOCK_SECONDS + 1)) is True


def test_paused_receiver_fails_the_delivery(db, night):
    event, hook = night
    delivery = hooks.enqueue_night(db, event)
    hook.is_active = False
    db.commit()
    result = hooks.deliver(db, delivery.id, send=lambda *args: 200)
    assert result.status == hooks.STATUS_FAILED and result.last_error == "receiver_disabled"


def test_ping_is_not_retried(db, night):
    _event, hook = night
    ping = hooks.queue_ping(db, hook)
    db.commit()
    assert json.loads(ping.payload)["type"] == "ping"
    result = hooks.deliver(db, ping.id, send=lambda *args: 404)
    assert result.status == hooks.STATUS_FAILED and result.last_error == "http_404"


def test_drain_sends_due_deliveries_and_prunes_old_log(db, night):
    event, hook = night
    first = hooks.enqueue_night(db, event)
    second = hooks.enqueue_night(db, event, "published")
    later = hooks.enqueue_night(db, event, "published")
    later.next_attempt_at = datetime(2099, 1, 1)
    old = WebhookDelivery(webhook_id=hook.id, event_type="ping", delivery_id="old", payload="{}",
                          status="delivered", created_at=datetime(2020, 1, 1))
    db.add(old)
    db.commit()
    counts = hooks.drain(db, send=lambda *args: 200)
    assert counts == {"due": 2, "delivered": 2, "retry": 0, "failed": 0, "skipped": 0, "pruned": 1}
    assert {row.id for row in db.query(WebhookDelivery).filter_by(status="delivered")} == {first.id, second.id}


def test_cli_drains_with_the_app_session(monkeypatch, db, night):
    event, _hook = night
    hooks.enqueue_night(db, event)
    db.commit()
    from app import db as db_module

    monkeypatch.setattr(db_module, "SessionLocal", lambda: db)
    monkeypatch.setattr(hooks, "send_http", lambda url, headers, body: 200)
    monkeypatch.setattr(db, "close", lambda: None)
    assert hooks.main([]) == 0
    assert db.query(WebhookDelivery).one().status == "delivered"


def test_enqueue_never_breaks_saving(db, night, monkeypatch):
    event, _hook = night

    def broken(*args, **kwargs):
        raise RuntimeError("bug")

    monkeypatch.setattr(hooks, "night_data", broken)
    assert hooks.enqueue_night(db, event) is None
    event.name = "Still saved"
    db.commit()
    assert db.get(Event, event.id).name == "Still saved"

