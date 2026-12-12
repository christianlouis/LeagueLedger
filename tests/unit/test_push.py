#!/usr/bin/env python3
"""Web Push opt-in (#279): validation, endpoints, night push, join request, deletion."""
import base64
import json
from datetime import date, datetime, time, timedelta

import pytest
from fastapi.testclient import TestClient
from itsdangerous import TimestampSigner
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.auth.middleware as auth_middleware
import app.db as app_db
from app import main, push
from app.models import Base, Event, League, PushDelivery, PushSubscription, User
from app.quiz_results import STATUS_DRAFT, ResultRow, replace_results
from app.templates_config import templates

ORIGIN = "http://testserver"
NIGHT_DAY = date(2026, 12, 10)
EVENING = datetime.combine(NIGHT_DAY, time(22, 15))
P256DH = "B" + "A" * 86
AUTH = "c" * 22


def sub(endpoint="https://fcm.googleapis.com/fcm/send/abc123"):
    return {"endpoint": endpoint, "keys": {"p256dh": P256DH, "auth": AUTH}}


@pytest.fixture()
def factory(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    for module in (app_db, auth_middleware):
        monkeypatch.setattr(module, "SessionLocal", session_factory)
    monkeypatch.setitem(templates.env.globals, "is_quizmaster", lambda user_id: False)
    keys = push.generate_keys()
    monkeypatch.setenv("VAPID_PUBLIC_KEY", keys["VAPID_PUBLIC_KEY"])
    monkeypatch.setenv("VAPID_PRIVATE_KEY", keys["VAPID_PRIVATE_KEY"])

    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    main.app.dependency_overrides[app_db.get_db] = override_get_db
    yield session_factory
    main.app.dependency_overrides.clear()
    engine.dispose()


@pytest.fixture()
def db(factory):
    session = factory()
    yield session
    session.close()


@pytest.fixture()
def sent(monkeypatch):
    calls = []

    def fake(subscription, payload):
        calls.append((subscription.endpoint, json.loads(payload)))
        return fake.status.get(subscription.endpoint, 201)

    fake.status = {}
    monkeypatch.setattr(push, "SEND", fake)
    fake.calls = calls
    return fake


def login(client, user_id):
    payload = base64.b64encode(json.dumps({"user_id": user_id}).encode())
    client.cookies.set("session", TimestampSigner(main.SECRET_KEY).sign(payload).decode())


def make_user(db, name, **extra):
    values = {"is_active": True, "is_verified": True}
    values.update(extra)
    account = User(username=name, email=f"{name}@example.com", **values)
    db.add(account)
    db.flush()
    return account


# --- validation ----------------------------------------------------------------

@pytest.mark.parametrize("endpoint", [
    "http://fcm.googleapis.com/fcm/send/x",          # not https
    "https://evil.example/fcm/send/x",               # unknown push service (SSRF)
    "https://fcm.googleapis.com.evil.example/x",     # lookalike
    "https://user@fcm.googleapis.com/x",             # userinfo
    "https://fcm.googleapis.com:8443/x",             # odd port
    "https://localhost/x",
    "https://fcm.googleapis.com/" + "x" * 1200,      # too long
])
def test_foreign_or_odd_endpoints_are_refused(endpoint):
    with pytest.raises(push.InvalidSubscription):
        push.parse_subscription(sub(endpoint))


@pytest.mark.parametrize("endpoint", [
    "https://fcm.googleapis.com/fcm/send/abc",
    "https://updates.push.services.mozilla.com/wpush/v2/abc",
    "https://web.push.apple.com/QGh2",
    "https://wns2-par02p.notify.windows.com/w/?token=abc",
])
def test_known_push_services_are_accepted(endpoint):
    assert push.parse_subscription(sub(endpoint))[0] == endpoint


def test_bad_keys_are_refused():
    for keys in ({"p256dh": "short", "auth": AUTH}, {"p256dh": P256DH, "auth": "<script>"}, None):
        with pytest.raises(push.InvalidSubscription):
            push.parse_subscription({"endpoint": sub()["endpoint"], "keys": keys})


def test_generated_keys_have_browser_lengths():
    keys = push.generate_keys()
    assert len(keys["VAPID_PUBLIC_KEY"]) == 87 and len(keys["VAPID_PRIVATE_KEY"]) == 43


# --- endpoints -------------------------------------------------------------------

def test_subscribe_needs_login_and_stores_one_row_per_device(factory, db):
    anna = make_user(db, "anna")
    db.commit()
    client = TestClient(main.app)
    config = client.get("/push/config").json()
    assert config["enabled"] and len(config["publicKey"]) == 87 and config["signedIn"] is False
    assert client.post("/push/subscribe", json=sub(), headers={"Origin": ORIGIN}).status_code == 401

    login(client, anna.id)
    for _ in range(2):  # same browser twice: still one row
        assert client.post("/push/subscribe", json=sub(), headers={"Origin": ORIGIN}).json() == {"ok": True}
    assert db.query(PushSubscription).count() == 1
    assert client.get("/push/config").json()["subscribed"] is True
    bad = client.post("/push/subscribe", json=sub("https://evil.example/x"), headers={"Origin": ORIGIN})
    assert bad.status_code == 400

    off = client.post("/push/unsubscribe", json={"endpoint": sub()["endpoint"]}, headers={"Origin": ORIGIN})
    assert off.json()["removed"] == 1 and db.query(PushSubscription).count() == 0


def test_subscribe_from_foreign_origin_is_rejected(factory, db):
    anna = make_user(db, "anna")
    db.commit()
    client = TestClient(main.app)
    login(client, anna.id)
    response = client.post("/push/subscribe", json=sub(), headers={"Origin": "https://evil.example"})
    assert response.status_code == 403
    assert db.query(PushSubscription).count() == 0


def test_subscribe_is_refused_when_push_is_off(factory, db, monkeypatch):
    monkeypatch.delenv("VAPID_PRIVATE_KEY")
    anna = make_user(db, "anna")
    db.commit()
    client = TestClient(main.app)
    login(client, anna.id)
    assert client.get("/push/config").json()["enabled"] is False
    assert client.post("/push/subscribe", json=sub(), headers={"Origin": ORIGIN}).status_code == 503


def test_device_moves_to_the_user_who_signs_in(db):
    anna, bert = make_user(db, "anna"), make_user(db, "bert")
    push.save_subscription(db, anna, sub())
    push.save_subscription(db, bert, sub())
    rows = db.query(PushSubscription).all()
    assert len(rows) == 1 and rows[0].user_id == bert.id


def test_subscriptions_per_user_are_capped(db):
    anna = make_user(db, "anna")
    for n in range(push.MAX_SUBSCRIPTIONS_PER_USER + 3):
        push.save_subscription(db, anna, sub(f"https://fcm.googleapis.com/fcm/send/{n}"))
    assert db.query(PushSubscription).filter_by(user_id=anna.id).count() == push.MAX_SUBSCRIPTIONS_PER_USER


# --- sending ---------------------------------------------------------------------

def test_gone_subscriptions_are_removed(db, sent):
    anna = make_user(db, "anna")
    push.save_subscription(db, anna, sub("https://fcm.googleapis.com/fcm/send/ok"))
    push.save_subscription(db, anna, sub("https://fcm.googleapis.com/fcm/send/gone"))
    sent.status["https://fcm.googleapis.com/fcm/send/gone"] = 410
    assert push.send_to_user(db, anna.id, "t", "b", "https://evil.example/", "x") == 1
    assert [row.endpoint for row in db.query(PushSubscription)] == ["https://fcm.googleapis.com/fcm/send/ok"]
    assert all(payload["url"] == "/" for _, payload in sent.calls)  # never a foreign link


@pytest.fixture()
def night(db):
    league = League(name="Rover League", slug="rover", is_active=True)
    db.add(league)
    db.flush()
    anna = make_user(db, "anna", language="en")
    bert = make_user(db, "bert")
    carl = make_user(db, "carl")  # played, but no device subscribed
    event = Event(league_id=league.id, name="Pub Quiz", location="Irish Rover",
                  event_date=datetime.combine(NIGHT_DAY, time(20, 0)), source="manual")
    db.add(event)
    db.flush()
    replace_results(db, event, league, [
        ResultRow("Quizzly Bears", 70, players=["anna", "carl"]),
        ResultRow("Last Orders", 10, players=["bert"]),
    ])
    push.save_subscription(db, anna, sub("https://fcm.googleapis.com/fcm/send/anna"))
    push.save_subscription(db, bert, sub("https://web.push.apple.com/bert"))
    db.commit()
    return {"event": event.id, "anna": anna.id, "bert": bert.id, "carl": carl.id}


def test_night_push_goes_once_to_each_player_in_their_language(db, sent, night):
    assert push.run_night_push(db, now=EVENING) == 2
    by_endpoint = dict(sent.calls)
    anna = by_endpoint["https://fcm.googleapis.com/fcm/send/anna"]
    bert = by_endpoint["https://web.push.apple.com/bert"]
    assert anna["title"] == "Rover League: results are out" and "place 1" in anna["body"]
    assert bert["title"] == "Rover League: Die Ergebnisse sind da" and "Platz 2" in bert["body"]
    assert anna["url"] == f"/leaderboard/nights/{night['event']}"
    assert push.run_night_push(db, now=EVENING + timedelta(minutes=15)) == 0  # idempotent
    assert db.query(PushDelivery).count() == 2


def test_night_push_waits_for_quiet_hours_and_skips_old_or_draft_nights(db, sent, night):
    assert push.run_night_push(db, now=datetime.combine(NIGHT_DAY + timedelta(days=1), time(2, 0))) == 0
    assert push.run_night_push(db, now=datetime.combine(NIGHT_DAY + timedelta(days=5), time(12, 0))) == 0
    db.get(Event, night["event"]).status = STATUS_DRAFT
    db.commit()
    assert push.run_night_push(db, now=datetime.combine(NIGHT_DAY + timedelta(days=1), time(9, 0))) == 0
    assert sent.calls == []


def test_night_push_is_silent_without_keys(db, sent, night, monkeypatch):
    monkeypatch.delenv("VAPID_PUBLIC_KEY")
    assert push.run_night_push(db, now=EVENING) == 0 and sent.calls == []


def test_join_request_push_reaches_captains(db, sent):
    captain = make_user(db, "cap")
    push.save_subscription(db, captain, sub())
    assert push.notify_join_request(db, [captain], "anna", "Quizzly Bears", 7) == 1
    payload = sent.calls[0][1]
    assert payload["url"] == "/teams/7" and "anna" in payload["body"] and "Quizzly Bears" in payload["title"]


def test_account_deletion_forgets_devices(db, night):
    push.delete_user_push(db, night["anna"])
    db.commit()
    assert db.query(PushSubscription).filter_by(user_id=night["anna"]).count() == 0


def test_service_worker_shows_pushes_and_opens_only_own_paths():
    from app.views.pwa import service_worker_source
    source = service_worker_source()
    assert "addEventListener('push'" in source and "notificationclick" in source
    assert "target.origin !== self.location.origin" in source
