#!/usr/bin/env python3
"""Outgoing results webhooks (#231): the pub's settings page and the publish paths.

Uses the world of test_public_api_v1 (pub A with quizmaster qm_a and publican
pub_a, pub B with qm_b; everything secret of B carries "Beta Secret").
"""
import json
import time

import pytest
from fastapi.testclient import TestClient
from test_public_api_v1 import SECRET, TOKEN, build_app, factory, login, world  # noqa: F401  (fixtures)

from app import outgoing_webhooks as hooks
from app.models import Event, PubWebhook, WebhookDelivery
from app.quiz_results import SECRET_ENV, compute_signature
from app.views import pub_webhooks, quiz_results

URL = "https://hooks.example.com/ll"


@pytest.fixture()
def sent(monkeypatch):
    calls = []

    def fake_send(url, headers, body):
        calls.append({"url": url, "headers": headers, "body": body})
        return 200

    monkeypatch.setattr(hooks, "send_http", fake_send)
    monkeypatch.setattr(hooks, "resolve_host", lambda host, port: ["93.184.216.34"])
    return calls


@pytest.fixture()
def client(factory, world, monkeypatch):  # noqa: F811
    monkeypatch.setenv(SECRET_ENV, "inbound-secret")
    app = build_app(factory)
    app.include_router(pub_webhooks.router, prefix="/quizmaster/pubs")
    app.include_router(quiz_results.router, prefix="/api")
    with TestClient(app, follow_redirects=False) as test_client:
        yield test_client


def hook_of(factory, pub_id):  # noqa: F811
    db = factory()
    try:
        hook = db.query(PubWebhook).filter_by(pub_id=pub_id).first()
        return (hook.id, hook.url, hook.secret_salt, hook.is_active) if hook else None
    finally:
        db.close()


def deliveries(factory):  # noqa: F811
    db = factory()
    try:
        return [(row.event_type, row.event_id, row.status, row.payload) for row in
                db.query(WebhookDelivery).order_by(WebhookDelivery.id)]
    finally:
        db.close()


def setup_hook(client, pub_id) -> str:
    response = client.post(f"/quizmaster/pubs/{pub_id}/webhook", data={"csrf_token": TOKEN, "url": URL})
    assert response.status_code == 200, response.text
    return response.text.split('data-new-secret', 1)[1].split('value="', 1)[1].split('"', 1)[0]


# --------------------------------------------------------------------------- #
# Settings page
# --------------------------------------------------------------------------- #

def test_publican_sets_up_the_webhook_and_sees_the_secret_once(client, factory, world, sent):  # noqa: F811
    login(client, world["users"]["pub_a"])
    pub_id = world["a"]["pub"]
    secret = setup_hook(client, pub_id)
    assert secret.startswith("whsec_")
    hook_id, url, salt, active = hook_of(factory, pub_id)
    assert url == URL and active and secret not in salt
    page = client.get(f"/quizmaster/pubs/{pub_id}/webhook")
    assert page.status_code == 200 and secret not in page.text and URL in page.text

    # Test event: signed with that secret, shown on the page, logged.
    response = client.post(f"/quizmaster/pubs/{pub_id}/webhook/test", data={"csrf_token": TOKEN})
    assert response.status_code == 200
    assert "HTTP 200" in response.text
    call = sent[-1]
    assert call["headers"]["X-LeagueLedger-Signature"] == compute_signature(
        secret, call["headers"]["X-LeagueLedger-Timestamp"], call["body"])
    assert json.loads(call["body"])["type"] == "ping"
    assert [row[0] for row in deliveries(factory)] == ["ping"]

    # New secret: shown once, the old one no longer matches.
    response = client.post(f"/quizmaster/pubs/{pub_id}/webhook/secret", data={"csrf_token": TOKEN})
    new_secret = response.text.split('data-new-secret', 1)[1].split('value="', 1)[1].split('"', 1)[0]
    assert new_secret != secret
    client.post(f"/quizmaster/pubs/{pub_id}/webhook/test", data={"csrf_token": TOKEN})
    call = sent[-1]
    assert call["headers"]["X-LeagueLedger-Signature"] == compute_signature(
        new_secret, call["headers"]["X-LeagueLedger-Timestamp"], call["body"])

    # Pause, resume, remove.
    assert client.post(f"/quizmaster/pubs/{pub_id}/webhook/toggle", data={"csrf_token": TOKEN}).status_code == 303
    assert hook_of(factory, pub_id)[3] is False
    client.post(f"/quizmaster/pubs/{pub_id}/webhook/toggle", data={"csrf_token": TOKEN})
    assert hook_of(factory, pub_id)[3] is True
    assert client.post(f"/quizmaster/pubs/{pub_id}/webhook/delete", data={"csrf_token": TOKEN}).status_code == 303
    assert hook_of(factory, pub_id) is None and deliveries(factory) == []


@pytest.mark.parametrize("url, code", [
    ("http://hooks.example.com/x", "https://"),
    ("https://10.0.0.1/x", "privat"),
    ("https://kubernetes.default.svc/x", "privat"),
])
def test_unsafe_receiver_addresses_are_refused(client, factory, world, sent, url, code):  # noqa: F811
    login(client, world["users"]["pub_a"])
    response = client.post(f"/quizmaster/pubs/{world['a']['pub']}/webhook", data={"csrf_token": TOKEN, "url": url})
    assert response.status_code == 400 and code in response.text
    assert hook_of(factory, world["a"]["pub"]) is None


def test_host_resolving_to_a_private_address_is_refused(client, factory, world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(hooks, "resolve_host", lambda host, port: ["169.254.169.254"])
    login(client, world["users"]["pub_a"])
    response = client.post(f"/quizmaster/pubs/{world['a']['pub']}/webhook", data={"csrf_token": TOKEN, "url": URL})
    assert response.status_code == 400 and hook_of(factory, world["a"]["pub"]) is None


@pytest.mark.parametrize("who", ["qm_b", "outsider", None])
def test_other_pubs_people_cannot_see_or_change_the_webhook(client, factory, world, sent, who):  # noqa: F811
    login(client, world["users"]["pub_a"])
    setup_hook(client, world["a"]["pub"])
    before = hook_of(factory, world["a"]["pub"])
    if who is None:
        client.cookies.clear()
    else:
        login(client, world["users"][who])
    pub_id = world["a"]["pub"]
    page = client.get(f"/quizmaster/pubs/{pub_id}/webhook")
    assert page.status_code == 303 and URL not in page.text
    for path, data in (("", {"url": "https://evil.example.com/x"}), ("/secret", {}), ("/test", {}),
                       ("/toggle", {}), ("/delete", {})):
        response = client.post(f"/quizmaster/pubs/{pub_id}/webhook{path}", data={"csrf_token": TOKEN, **data})
        assert response.status_code == 303 and "whsec_" not in response.text
    assert hook_of(factory, pub_id) == before
    assert deliveries(factory) == []


def test_quizmaster_of_the_pub_may_manage_it_and_csrf_is_required(client, factory, world, sent):  # noqa: F811
    login(client, world["users"]["qm_a"])
    pub_id = world["a"]["pub"]
    response = client.post(f"/quizmaster/pubs/{pub_id}/webhook", data={"csrf_token": "wrong", "url": URL})
    assert response.status_code == 403 and hook_of(factory, pub_id) is None
    setup_hook(client, pub_id)
    assert hook_of(factory, pub_id) is not None


# --------------------------------------------------------------------------- #
# Publishing sends the night
# --------------------------------------------------------------------------- #

def results_form(league_id, venue, action="publish"):
    return {"csrf_token": TOKEN, "league_id": str(league_id), "venue": venue, "name": "Webhook Night",
            "event_date": "2026-11-20", "quizmaster_name": "Q", "action": action, "confirm_new": "1",
            "team_name": ["Alpha Team One", "Alpha Team Two"], "points": ["50", "40"],
            "players": ["Anna Maria Müller, Ben", ""]}


def test_publishing_on_the_quizmaster_form_sends_the_results(client, factory, world, sent):  # noqa: F811
    login(client, world["users"]["pub_a"])
    secret = setup_hook(client, world["a"]["pub"])
    login(client, world["users"]["qm_a"])
    response = client.post("/quizmaster/results/new", data=results_form(world["a"]["league"], "Pub Alpha", "draft"))
    assert response.status_code == 303
    assert sent == []  # a draft is not sent

    db = factory()
    event = db.query(Event).filter_by(name="Webhook Night").one()
    event_id = event.id
    db.close()
    form = results_form(world["a"]["league"], "Pub Alpha")
    response = client.post(f"/quizmaster/events/{event_id}/edit", data=form)
    assert response.status_code == 303
    assert len(sent) == 1
    body = json.loads(sent[0]["body"])
    assert body["type"] == "quiz_night.published"
    assert body["data"]["night"]["id"] == event_id
    assert [row["team"]["name"] for row in body["data"]["night"]["results"]] == ["Alpha Team One", "Alpha Team Two"]
    text = sent[0]["body"].decode()
    assert "@example.com" not in text and "Anna" not in text and "Ben" not in text  # no players, no e-mails
    assert sent[0]["headers"]["X-LeagueLedger-Signature"] == compute_signature(
        secret, sent[0]["headers"]["X-LeagueLedger-Timestamp"], sent[0]["body"])

    # A correction of the published night is an update.
    response = client.post(f"/quizmaster/events/{event_id}/edit", data={**form, "points": ["51", "40"]})
    assert response.status_code == 303
    assert json.loads(sent[1]["body"])["type"] == "quiz_night.updated"
    assert [row[2] for row in deliveries(factory)] == ["delivered", "delivered"]


def test_nights_of_other_pubs_go_to_nobody_else(client, factory, world, sent):  # noqa: F811
    login(client, world["users"]["pub_a"])
    setup_hook(client, world["a"]["pub"])
    login(client, world["users"]["qm_b"])
    form = {**results_form(world["b"]["league"], "Pub Beta"), "team_name": ["Beta Team One", "Beta Team Two"]}
    assert client.post("/quizmaster/results/new", data=form).status_code == 303
    assert sent == [] and deliveries(factory) == []


def test_inbound_results_webhook_triggers_the_outgoing_one(client, factory, world, sent):  # noqa: F811
    login(client, world["users"]["pub_a"])
    setup_hook(client, world["a"]["pub"])
    client.cookies.clear()
    payload = {"event_id": "qz-1", "source": "quizarium", "league": "liga-a", "venue": "Pub Alpha",
               "name": "Imported", "date": "2026-11-21T20:00:00+01:00",
               "quizmaster": {"name": "Q", "email": "qm@example.com"},
               "results": [{"team_name": "Alpha Team One", "points": 30, "players": ["Carla Secret"]},
                           {"team_name": "Alpha Team Two", "points": 20}]}
    body = json.dumps(payload).encode()
    ts = str(int(time.time()))
    response = client.post("/api/v1/results", content=body, headers={
        "Content-Type": "application/json", "X-LeagueLedger-Timestamp": ts,
        "X-LeagueLedger-Signature": compute_signature("inbound-secret", ts, body)})
    assert response.status_code == 201, response.text
    assert len(sent) == 1
    text = sent[0]["body"].decode()
    assert json.loads(text)["data"]["night"]["name"] == "Imported"
    assert "qm@example.com" not in text and "Carla" not in text
    # The same delivery again (duplicate) sends nothing new.
    response = client.post("/api/v1/results", content=body, headers={
        "Content-Type": "application/json", "X-LeagueLedger-Timestamp": ts,
        "X-LeagueLedger-Signature": compute_signature("inbound-secret", ts, body)})
    assert response.status_code == 200 and len(sent) == 1


def test_failed_send_after_publish_stays_in_the_outbox(client, factory, world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(hooks, "resolve_host", lambda host, port: ["93.184.216.34"])
    monkeypatch.setattr(hooks, "send_http", lambda url, headers, body: 503)
    login(client, world["users"]["pub_a"])
    setup_hook(client, world["a"]["pub"])
    login(client, world["users"]["qm_a"])
    assert client.post("/quizmaster/results/new",
                       data=results_form(world["a"]["league"], "Pub Alpha")).status_code == 303
    rows = deliveries(factory)
    assert [(row[0], row[2]) for row in rows] == [("quiz_night.published", "pending")]
    db = factory()
    row = db.query(WebhookDelivery).one()
    assert row.attempts == 1 and row.last_error == "http_503" and row.next_attempt_at is not None
    db.close()
    page = client.get(f"/quizmaster/pubs/{world['a']['pub']}/webhook")
    assert "http_503" in page.text and SECRET not in page.text
