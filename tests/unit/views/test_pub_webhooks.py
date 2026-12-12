#!/usr/bin/env python3
"""Outbound webhooks per pub (#231): URL guard, outbox, signing, retries, management page."""
import json
import re
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient
from starlette.middleware.sessions import SessionMiddleware

from app import outbound_webhooks as ow
from app.models import Event, League, LeagueQuizmaster, Pub, PubPublican, PubWebhook, User, WebhookDelivery
from app.quiz_results import SECRET_ENV, compute_signature, verify_signature
from app.templates_config import templates
from app.views import pub_pages, pub_webhooks

APP_DIR = Path(__file__).resolve().parents[3] / "app"
PUBLIC = ["93.184.216.34"]


def public_resolver(host, port):
    return PUBLIC


class Recorder:
    """httpx transport that records requests and answers with a fixed status."""

    def __init__(self, status=200, exc=None):
        self.status = status
        self.exc = exc
        self.requests = []

    def __call__(self, request):
        self.requests.append(request)
        if self.exc:
            raise self.exc
        return httpx.Response(self.status)

    def transport(self):
        return httpx.MockTransport(self)


# --------------------------------------------------------------------------- #
# URL guard
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("raw,expected", [
    ("https://hooks.zapier.com/hooks/catch/1/abc/", "https://hooks.zapier.com/hooks/catch/1/abc/"),
    (" https://Example.COM ", "https://example.com/"),
    ("https://example.com:443/x?y=1", "https://example.com/x?y=1"),
    ("https://example.com:8443/x", "https://example.com:8443/x"),
])
def test_urls_are_normalized(raw, expected):
    assert ow.normalize_url(raw) == expected


@pytest.mark.parametrize("raw,code", [
    ("", "missing_url"),
    ("http://example.com/hook", "https_only"),
    ("ftp://example.com", "https_only"),
    ("https://user:pw@example.com/", "invalid_url"),
    ("https://localhost/hook", "private_address"),
    ("https://litellm/anthropic", "private_address"),
    ("https://litellm.litellm.svc.cluster.local:4000/", "private_address"),
    ("https://10.0.0.5/", "private_address"),
    ("https://127.0.0.1/", "private_address"),
    ("https://169.254.169.254/latest/meta-data", "private_address"),
    ("https://[::1]/", "private_address"),
    ("https://[::ffff:10.0.0.1]/", "private_address"),
    ("https://100.64.0.1/", "private_address"),
    ("https://example.com:99999/", "invalid_url"),
    ("https://" + "a" * 600 + ".com/", "url_too_long"),
])
def test_bad_urls_are_refused(raw, code):
    with pytest.raises(ow.WebhookUrlError) as exc:
        ow.normalize_url(raw)
    assert str(exc.value) == code


def test_dns_must_resolve_to_public_addresses_only():
    assert ow.resolve_public("https://example.com/x", public_resolver) == ("example.com", PUBLIC[0], 443)
    for addresses in (["10.1.2.3"], [PUBLIC[0], "192.168.0.1"], ["fd00::1"]):
        with pytest.raises(ow.WebhookUrlError, match="private_address"):
            ow.resolve_public("https://example.com/x", lambda host, port, a=addresses: a)

    def broken(host, port):
        raise OSError("nxdomain")

    with pytest.raises(ow.WebhookUrlError, match="dns_failed"):
        ow.resolve_public("https://example.com/x", broken)


@pytest.mark.parametrize("old,new,expected", [
    (None, "published", "night.published"),
    ("draft", "published", "night.published"),
    ("planned", "published", "night.published"),
    ("published", "published", "night.updated"),
    ("published", "draft", "night.unpublished"),
    (None, "draft", None),
    ("draft", "draft", None),
])
def test_change_types(old, new, expected):
    assert ow.change_type(old, new) == expected


# --------------------------------------------------------------------------- #
# Outbox via the real publishing paths
# --------------------------------------------------------------------------- #

@pytest.fixture()
def rover(db_session):
    league = League(name="Rover Liga", slug="irish-rover", is_active=True)
    pub = Pub(name="Irish Rover", slug="irish-rover", is_active=True)
    qm = User(username="anna", email="anna@example.com", first_name="Anna")
    db_session.add_all([league, pub, qm])
    db_session.commit()
    league.pub_id = pub.id
    db_session.add(LeagueQuizmaster(league_id=league.id, user_id=qm.id, venue="Irish Rover"))
    hook = PubWebhook(pub_id=pub.id, url="https://hooks.example.com/rover", secret="whsec_test", is_active=True)
    db_session.add(hook)
    db_session.commit()
    return {"league": league, "pub": pub, "qm": qm, "hook": hook}


def login(client, user):
    client.get(f"/_test/login/{user.id}")


def form_token(client, url="/quizmaster/results/new"):
    page = client.get(url)
    assert page.status_code == 200, page.text
    return re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)


def submission(token, league, **overrides):
    data = {
        "csrf_token": token, "league_id": str(league.id), "venue": "Irish Rover", "name": "Pub Quiz",
        "event_date": date.today().isoformat(), "quizmaster_name": "Anna",
        "team_name": ["Quizzly Bears", "New Team", ""], "points": ["10", "7,5", ""],
    }
    data.update(overrides)
    return data


def deliveries(db):
    db.expire_all()
    return db.query(WebhookDelivery).order_by(WebhookDelivery.id).all()


def test_publish_correct_and_unpublish_queue_messages(client, db_session, rover):
    login(client, rover["qm"])
    client.post("/quizmaster/results/new", data=submission(form_token(client), rover["league"]))
    event = db_session.query(Event).one()
    [first] = deliveries(db_session)
    assert first.event_type == "night.published" and first.status == "pending"
    body = json.loads(first.body)
    assert body["id"] == first.uuid
    assert body["pub"]["slug"] == "irish-rover"
    assert body["league"]["slug"] == "irish-rover"
    assert body["night"]["id"] == event.id and body["night"]["teams"] == 2
    assert body["night"]["url"].endswith(f"/leaderboard/nights/{event.id}")
    assert body["results"] == [
        {"place": 1, "team": "Quizzly Bears", "quiz_points": 10, "league_points": 10},
        {"place": 2, "team": "New Team", "quiz_points": 7.5, "league_points": 8},
    ]
    # Privacy: no player names or e-mail addresses in the body.
    assert "anna@example.com" not in first.body and "players" not in first.body

    edit_url = f"/quizmaster/events/{event.id}/edit"
    client.post(edit_url, data=submission(form_token(client, edit_url), rover["league"],
                                          team_name=["Quizzly Bears"], points=["3"]))
    client.post(edit_url, data=submission(form_token(client, edit_url), rover["league"], action="draft",
                                          team_name=["Quizzly Bears"], points=["3"]))
    assert [d.event_type for d in deliveries(db_session)] == ["night.published", "night.updated", "night.unpublished"]
    assert json.loads(deliveries(db_session)[2].body)["results"] == []


def test_drafts_and_other_pubs_send_nothing(client, db_session, rover):
    other = Pub(name="Other Pub", slug="other-pub", is_active=True)
    db_session.add(other)
    db_session.commit()
    db_session.add(PubWebhook(pub_id=other.id, url="https://other.example.com/", secret="x", is_active=True))
    db_session.commit()
    login(client, rover["qm"])
    client.post("/quizmaster/results/new", data=submission(form_token(client), rover["league"], action="draft"))
    assert deliveries(db_session) == []
    client.post("/quizmaster/results/new", data=submission(form_token(client), rover["league"],
                                                            event_date=(date.today() - timedelta(days=1)).isoformat()))
    assert [d.webhook_id for d in deliveries(db_session)] == [rover["hook"].id]


def test_paused_receiver_gets_nothing(client, db_session, rover):
    rover["hook"].is_active = False
    db_session.commit()
    login(client, rover["qm"])
    client.post("/quizmaster/results/new", data=submission(form_token(client), rover["league"]))
    assert db_session.query(Event).count() == 1
    assert deliveries(db_session) == []


def test_inbound_results_webhook_triggers_outbound(client, db_session, rover, monkeypatch):
    monkeypatch.setenv(SECRET_ENV, "inbound")
    body = {"event_id": "quiz-1", "source": "quizarium", "league": "irish-rover", "venue": "Irish Rover",
            "name": "Pub Quiz", "date": "2026-11-27T20:00:00+01:00",
            "results": [{"team_name": "A", "points": 10}, {"team_name": "B", "points": 8}]}

    def post(payload):
        raw = json.dumps(payload).encode()
        ts = str(int(time.time()))
        return client.post("/api/v1/results", content=raw, headers={
            "Content-Type": "application/json", "X-LeagueLedger-Timestamp": ts,
            "X-LeagueLedger-Signature": compute_signature("inbound", ts, raw)})

    assert post(body).status_code == 201
    assert post(body).status_code == 200  # duplicate: no second message
    body["results"][1]["points"] = 11
    assert post(body).status_code == 200
    assert [d.event_type for d in deliveries(db_session)] == ["night.published", "night.updated"]
    assert json.loads(deliveries(db_session)[1].body)["results"][0]["team"] == "B"


def test_a_broken_webhook_never_blocks_publishing(client, db_session, rover, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("payload bug")

    monkeypatch.setattr(ow, "night_payload", boom)
    login(client, rover["qm"])
    response = client.post("/quizmaster/results/new", data=submission(form_token(client), rover["league"]),
                           follow_redirects=False)
    assert response.status_code == 303
    assert db_session.query(Event).one().status == "published"


# --------------------------------------------------------------------------- #
# Sending
# --------------------------------------------------------------------------- #

def queued(db, hook, now):
    delivery = ow.enqueue(db, hook, ow.EVENT_PING, ow.ping_payload(hook.pub, "11111111-2222-3333-4444-555555555555"),
                          now=now)
    db.commit()
    return delivery


def test_delivery_is_signed_and_goes_to_the_checked_ip(db_session, rover):
    now = datetime(2026, 12, 12, 20, 0)
    delivery = queued(db_session, rover["hook"], now)
    recorder = Recorder(204)
    stats = ow.deliver_due(db_session, now=now, resolver=public_resolver, transport=recorder.transport())
    assert stats == {"sent": 1, "failed": 0, "skipped": 0}
    [request] = recorder.requests
    assert request.url.host == PUBLIC[0] and request.url.path == "/rover"
    assert request.headers["host"] == "hooks.example.com"
    assert request.extensions["sni_hostname"] == "hooks.example.com"
    assert request.headers["x-leagueledger-event"] == "ping"
    assert request.headers["x-leagueledger-delivery"] == delivery.uuid
    assert verify_signature(["whsec_test"], request.headers["x-leagueledger-timestamp"],
                            request.headers["x-leagueledger-signature"], request.content) is None
    db_session.refresh(delivery)
    assert delivery.status == "sent" and delivery.attempts == 1 and delivery.last_status_code == 204
    assert rover["hook"].last_success_at == now


def test_failures_back_off_then_give_up(db_session, rover):
    now = datetime(2026, 12, 12, 20, 0)
    delivery = queued(db_session, rover["hook"], now)
    recorder = Recorder(500)
    for attempt_no, delay in enumerate(ow.RETRY_DELAYS, start=1):
        ow.deliver_due(db_session, now=now, resolver=public_resolver, transport=recorder.transport())
        db_session.refresh(delivery)
        assert delivery.status == "pending" and delivery.attempts == attempt_no
        assert delivery.next_attempt_at == now + timedelta(seconds=delay)
        assert delivery.last_error == "HTTP 500"
        # Not due yet: nothing happens a second before.
        assert ow.deliver_due(db_session, now=delivery.next_attempt_at - timedelta(seconds=1),
                              resolver=public_resolver, transport=recorder.transport())["sent"] == 0
        now = delivery.next_attempt_at
    ow.deliver_due(db_session, now=now, resolver=public_resolver, transport=recorder.transport())
    db_session.refresh(delivery)
    assert delivery.status == "failed" and delivery.attempts == ow.MAX_ATTEMPTS
    assert len(recorder.requests) == ow.MAX_ATTEMPTS
    ow.retry(db_session, delivery, now=now)
    assert delivery.status == "pending" and delivery.attempts == 0


def test_network_errors_and_dns_rebinding_are_failures(db_session, rover):
    now = datetime(2026, 12, 12, 20, 0)
    delivery = queued(db_session, rover["hook"], now)
    recorder = Recorder(exc=httpx.ConnectTimeout("slow"))
    ow.deliver_due(db_session, now=now, resolver=public_resolver, transport=recorder.transport())
    db_session.refresh(delivery)
    assert delivery.last_error == "timeout" and delivery.status == "pending"

    later = delivery.next_attempt_at
    recorder = Recorder(200)
    ow.deliver_due(db_session, now=later, resolver=lambda h, p: ["10.43.0.10"], transport=recorder.transport())
    db_session.refresh(delivery)
    assert recorder.requests == []
    assert delivery.last_error == "private_address"


def test_a_leased_delivery_is_not_sent_twice(db_session, rover):
    now = datetime(2026, 12, 12, 20, 0)
    delivery = queued(db_session, rover["hook"], now)
    assert ow.claim(db_session, delivery, now) is True
    assert ow.claim(db_session, delivery, now) is False  # second replica
    # The lease runs out: a crashed sender's delivery is picked up again.
    assert ow.claim(db_session, delivery, now + timedelta(seconds=ow.LEASE_SECONDS)) is True


def test_prune_keeps_pending_and_recent(db_session, rover):
    now = datetime(2026, 12, 12, 20, 0)
    old = queued(db_session, rover["hook"], now - timedelta(days=40))
    old.status = "sent"
    ow.enqueue(db_session, rover["hook"], "ping", {"id": "p-1"}, now=now - timedelta(days=40))
    recent = ow.enqueue(db_session, rover["hook"], "ping", {"id": "p-2"}, now=now)
    recent.status = "sent"
    db_session.commit()
    assert ow.prune(db_session, now=now) == 1
    assert {d.uuid for d in db_session.query(WebhookDelivery)} == {"p-1", "p-2"}


# --------------------------------------------------------------------------- #
# Management page
# --------------------------------------------------------------------------- #

@pytest.fixture()
def page_client(session_factory, monkeypatch):
    monkeypatch.setitem(templates.env.globals, "is_quizmaster", lambda user_id: False)
    recorder = Recorder(200)
    monkeypatch.setattr(pub_webhooks, "resolver", public_resolver)
    monkeypatch.setattr(pub_webhooks, "transport", recorder.transport())

    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app = FastAPI()
    app.add_middleware(SessionMiddleware, secret_key="test-secret")
    app.mount("/static", StaticFiles(directory=str(APP_DIR / "static")), name="static")
    app.include_router(pub_webhooks.manage_router, prefix="/quizmaster/pubs")
    app.dependency_overrides[pub_pages.get_db] = override_get_db

    @app.get("/_test/login/{user_id}")
    async def _login(request: Request, user_id: int):
        request.session["user_id"] = user_id
        return {"ok": True}

    @app.get("/auth/login")
    async def _auth():
        return {"login": True}

    with TestClient(app) as test_client:
        test_client.recorder = recorder
        yield test_client


@pytest.fixture()
def pub_people(db_session):
    pub = Pub(name="Irish Rover", slug="irish-rover", is_active=True)
    publican = User(username="wirt", email="wirt@example.com")
    stranger = User(username="stranger", email="stranger@example.com")
    db_session.add_all([pub, publican, stranger])
    db_session.commit()
    db_session.add(PubPublican(pub_id=pub.id, user_id=publican.id))
    db_session.commit()
    return {"pub": pub, "publican": publican, "stranger": stranger}


def page_token(client, pub):
    page = client.get(f"/quizmaster/pubs/{pub.id}/webhooks?lang=en")
    assert page.status_code == 200, page.text
    return re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1), page


def test_publican_adds_tests_rotates_and_deletes_a_receiver(page_client, db_session, pub_people):
    pub = pub_people["pub"]
    login(page_client, pub_people["publican"])
    token, page = page_token(page_client, pub)
    assert "Add receiver" in page.text

    response = page_client.post(f"/quizmaster/pubs/{pub.id}/webhooks",
                                data={"csrf_token": token, "url": "https://hooks.zapier.com/hooks/catch/1/x/"},
                                follow_redirects=False)
    assert response.status_code == 303
    hook = db_session.query(PubWebhook).one()
    assert hook.secret.startswith("whsec_") and hook.created_by == pub_people["publican"].id
    _, page = page_token(page_client, pub)
    assert hook.secret in page.text

    response = page_client.post(f"/quizmaster/pubs/{pub.id}/webhooks/{hook.id}/test", data={"csrf_token": token},
                                follow_redirects=False)
    assert response.headers["location"].endswith("msg=test_ok")
    assert len(page_client.recorder.requests) == 1
    assert deliveries(db_session)[0].status == "sent"

    old_secret = hook.secret
    page_client.post(f"/quizmaster/pubs/{pub.id}/webhooks/{hook.id}/rotate", data={"csrf_token": token})
    db_session.expire_all()
    assert db_session.get(PubWebhook, hook.id).secret != old_secret

    page_client.post(f"/quizmaster/pubs/{pub.id}/webhooks/{hook.id}/toggle", data={"csrf_token": token})
    db_session.expire_all()
    assert db_session.get(PubWebhook, hook.id).is_active is False

    page_client.post(f"/quizmaster/pubs/{pub.id}/webhooks/{hook.id}/delete", data={"csrf_token": token})
    db_session.expire_all()
    assert db_session.query(PubWebhook).count() == 0
    assert db_session.query(WebhookDelivery).count() == 0


def test_page_refuses_private_and_http_urls_and_limits_receivers(page_client, db_session, pub_people):
    pub = pub_people["pub"]
    login(page_client, pub_people["publican"])
    token, _ = page_token(page_client, pub)
    for url, text in (("http://example.com/", "Only https"), ("https://10.0.0.1/", "private network")):
        response = page_client.post(f"/quizmaster/pubs/{pub.id}/webhooks?lang=en",
                                    data={"csrf_token": token, "url": url})
        assert response.status_code == 400 and text in response.text
    for n in range(ow.MAX_WEBHOOKS_PER_PUB):
        page_client.post(f"/quizmaster/pubs/{pub.id}/webhooks", data={"csrf_token": token,
                                                                     "url": f"https://h{n}.example.com/"})
    response = page_client.post(f"/quizmaster/pubs/{pub.id}/webhooks",
                                data={"csrf_token": token, "url": "https://more.example.com/"})
    assert response.status_code == 400
    assert db_session.query(PubWebhook).count() == ow.MAX_WEBHOOKS_PER_PUB


def test_strangers_and_missing_csrf_are_refused(page_client, db_session, pub_people):
    pub = pub_people["pub"]
    hook = PubWebhook(pub_id=pub.id, url="https://hooks.example.com/", secret="whsec_keep", is_active=True)
    db_session.add(hook)
    db_session.commit()

    assert page_client.get(f"/quizmaster/pubs/{pub.id}/webhooks", follow_redirects=False).status_code == 303
    login(page_client, pub_people["stranger"])
    response = page_client.get(f"/quizmaster/pubs/{pub.id}/webhooks", follow_redirects=False)
    assert response.status_code == 303 and "whsec_keep" not in response.text
    page_client.post(f"/quizmaster/pubs/{pub.id}/webhooks/{hook.id}/rotate", data={})
    db_session.expire_all()
    assert db_session.get(PubWebhook, hook.id).secret == "whsec_keep"

    login(page_client, pub_people["publican"])
    response = page_client.post(f"/quizmaster/pubs/{pub.id}/webhooks/{hook.id}/delete", data={})
    assert response.status_code == 403
    assert db_session.query(PubWebhook).count() == 1
