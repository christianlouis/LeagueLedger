#!/usr/bin/env python3
"""Native store app (app/mobile.py): pub picker, login hand-over, push, app links, wallet link."""
import base64
import hashlib
import json
import re
import secrets
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from itsdangerous import TimestampSigner
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.auth.middleware as auth_middleware
import app.db as app_db
from app import main, mobile, push, tenant
from app.models import Base, MobileDevice, MobileLoginCode, Pub, User
from app.templates_config import templates
from app.utils.rate_limit import RateLimiter
from app.views import mobile as mobile_views
from app.views import wallet as wallet_views

ORIGIN = "http://testserver"
APP = {mobile.APP_HEADER: "1"}
TOKEN = "ExponentPushToken[abcdefghijklmnopqrstuv]"


@pytest.fixture()
def factory(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    for module in (app_db, auth_middleware):
        monkeypatch.setattr(module, "SessionLocal", session_factory)
    monkeypatch.setattr(tenant, "directory", tenant.ThemeDirectory(session_factory))
    monkeypatch.setitem(templates.env.globals, "is_quizmaster", lambda user_id: False)
    monkeypatch.delenv("VAPID_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("VAPID_PRIVATE_KEY", raising=False)
    monkeypatch.delenv("MOBILE_PUSH_ENABLED", raising=False)
    monkeypatch.setattr(mobile_views, "code_limiter", RateLimiter(max_requests=1000, window_seconds=60))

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
def expo(monkeypatch):
    calls = []

    def fake(messages):
        calls.append(messages)
        return [{"status": "error", "details": {"error": fake.errors[m["to"]]}} if m["to"] in fake.errors
                else {"status": "ok", "id": "x"} for m in messages]

    fake.errors = {}
    fake.calls = calls
    monkeypatch.setattr(mobile, "SEND", fake)
    return fake


def login(client, user_id):
    payload = base64.b64encode(json.dumps({"user_id": user_id}).encode())
    client.cookies.set("session", TimestampSigner(main.SECRET_KEY).sign(payload).decode())


def make_user(db, name, **extra):
    values = {"is_active": True, "is_verified": True}
    values.update(extra)
    account = User(username=name, email=f"{name}@example.com", **values)
    db.add(account)
    db.commit()
    return account


def pkce():
    verifier = secrets.token_urlsafe(48)
    return verifier, mobile.challenge_for(verifier)


# --- home pub picker -------------------------------------------------------------

def test_pub_picker_lists_active_real_pubs_only(db):
    db.add_all([
        Pub(name="Irish Rover", slug="irish-rover", city="Hamburg", is_active=True),
        Pub(name="Demo Pub", slug="demo", is_active=True, is_demo=True),
        Pub(name="Closed Pub", slug="closed", is_active=False),
    ])
    db.commit()
    data = TestClient(main.app).get("/mobile/pubs").json()["pubs"]
    assert [p["slug"] for p in data] == ["irish-rover"]
    assert data[0]["home"] == "/?pub=irish-rover" and data[0]["city"] == "Hamburg"
    assert re.match(r"^#[0-9a-f]{6}$", data[0]["themeColor"])


# --- login hand-over -------------------------------------------------------------

def test_login_start_needs_a_challenge_and_known_provider():
    client = TestClient(main.app)
    assert client.get("/mobile/login?challenge=short", follow_redirects=False).status_code == 400
    _, challenge = pkce()
    start = client.get(f"/mobile/login?challenge={challenge}", follow_redirects=False)
    assert start.status_code == 303 and start.headers["location"].startswith("/auth/login?next=%2Fmobile%2Flogin%2Fdone")
    bad = client.get(f"/mobile/login?challenge={challenge}&provider=evil", follow_redirects=False)
    assert bad.status_code == 400


def test_full_hand_over_logs_the_app_in_once(factory, db):
    anna = make_user(db, "anna")
    verifier, challenge = pkce()
    browser = TestClient(main.app)
    login(browser, anna.id)
    page = browser.get(f"/mobile/login/done?challenge={challenge}")
    assert page.status_code == 200 and "anna" in page.text
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
    handed = browser.post("/mobile/login/done", data={"challenge": challenge, "csrf_token": csrf},
                          headers={"Origin": ORIGIN}, follow_redirects=False)
    assert handed.status_code == 303
    target = urlsplit(handed.headers["location"])
    assert (target.scheme, target.netloc) == ("leagueledger", "auth")
    code = parse_qs(target.query)["code"][0]
    assert db.query(MobileLoginCode).one().code_hash == hashlib.sha256(code.encode()).hexdigest()

    app_view = TestClient(main.app)
    # without the app header (a link on a foreign page): no login
    planted = app_view.get(f"/mobile/login/exchange?code={code}&verifier={verifier}", follow_redirects=False)
    assert planted.headers["location"] == "/auth/login"
    # wrong verifier: no login, code still unused
    wrong = app_view.get(f"/mobile/login/exchange?code={code}&verifier={'x' * 50}", headers=APP,
                         follow_redirects=False)
    assert wrong.headers["location"].startswith("/auth/login?error=")
    ok = app_view.get(f"/mobile/login/exchange?code={code}&verifier={verifier}&next=/teams/7", headers=APP,
                      follow_redirects=False)
    assert ok.status_code == 303 and ok.headers["location"] == "/teams/7"
    assert app_view.get("/mobile/push").json()["signedIn"] is True
    # spent: a replay does nothing
    again = TestClient(main.app).get(f"/mobile/login/exchange?code={code}&verifier={verifier}", headers=APP,
                                     follow_redirects=False)
    assert again.headers["location"].startswith("/auth/login?error=")


def test_hand_over_needs_the_tap(factory, db):
    anna = make_user(db, "anna")
    _, challenge = pkce()
    browser = TestClient(main.app)
    login(browser, anna.id)
    browser.get(f"/mobile/login/done?challenge={challenge}")
    forged = browser.post("/mobile/login/done", data={"challenge": challenge, "csrf_token": "nope"},
                          headers={"Origin": ORIGIN}, follow_redirects=False)
    assert forged.headers["location"] == "/" and db.query(MobileLoginCode).count() == 0
    foreign = browser.post("/mobile/login/done", data={"challenge": challenge},
                           headers={"Origin": "https://evil.example"}, follow_redirects=False)
    assert foreign.status_code == 403


def test_expired_code_is_refused(db):
    anna = make_user(db, "anna")
    verifier, challenge = pkce()
    code = mobile.issue_code(db, anna, challenge)
    row = db.query(MobileLoginCode).one()
    row.expires_at = row.expires_at - timedelta(minutes=5)
    db.commit()
    assert mobile.redeem_code(db, code, verifier) is None


def test_redirect_next_stays_on_site(factory, db):
    anna = make_user(db, "anna")
    verifier, challenge = pkce()
    code = mobile.issue_code(db, anna, challenge)
    response = TestClient(main.app).get(
        f"/mobile/login/exchange?code={code}&verifier={verifier}&next=//evil.example", headers=APP,
        follow_redirects=False)
    assert response.headers["location"] == "/dashboard"


# --- push ------------------------------------------------------------------------

def test_register_and_remove_device(factory, db):
    anna = make_user(db, "anna")
    client = TestClient(main.app)
    assert client.post("/mobile/push", json={"token": TOKEN}, headers={"Origin": ORIGIN}).status_code == 401
    login(client, anna.id)
    for _ in range(2):
        body = {"token": TOKEN, "platform": "ios", "appVersion": "1.0.0"}
        assert client.post("/mobile/push", json=body, headers={"Origin": ORIGIN}).json() == {"ok": True}
    device = db.query(MobileDevice).one()
    assert (device.platform, device.app_version) == ("ios", "1.0.0")
    assert client.get(f"/mobile/push?token={TOKEN}").json()["subscribed"] is True
    bad = client.post("/mobile/push", json={"token": "https://evil.example"}, headers={"Origin": ORIGIN})
    assert bad.status_code == 400
    off = client.post("/mobile/push/remove", json={"token": TOKEN}, headers={"Origin": ORIGIN})
    assert off.json()["removed"] == 1


def test_push_reaches_the_app_without_web_push_keys(db, expo):
    anna = make_user(db, "anna")
    mobile.save_device(db, anna, {"token": TOKEN, "platform": "android"})
    gone = "ExponentPushToken[gonegonegonegonegone]"
    mobile.save_device(db, anna, {"token": gone})
    expo.errors[gone] = "DeviceNotRegistered"
    assert not push.enabled()
    assert push.send_to_user(db, anna.id, "Rover", "Results are out", "https://evil.example", "night-1") == 1
    message = expo.calls[0][0]
    assert message["data"]["url"] == "/" and message["title"] == "Rover"
    assert [d.token for d in db.query(MobileDevice)] == [TOKEN]


def test_app_push_can_be_switched_off(db, expo, monkeypatch):
    monkeypatch.setenv("MOBILE_PUSH_ENABLED", "0")
    anna = make_user(db, "anna")
    mobile.save_device(db, anna, {"token": TOKEN})
    assert push.send_to_user(db, anna.id, "t", "b", "/", "x") == 0 and expo.calls == []


def test_account_deletion_forgets_devices_and_codes(db):
    anna = make_user(db, "anna")
    mobile.save_device(db, anna, {"token": TOKEN})
    mobile.issue_code(db, anna, pkce()[1])
    push.delete_user_push(db, anna.id)
    db.commit()
    assert db.query(MobileDevice).count() == 0 and db.query(MobileLoginCode).count() == 0


# --- app links -------------------------------------------------------------------

def test_app_links_only_when_configured(monkeypatch):
    client = TestClient(main.app)
    monkeypatch.delenv("MOBILE_IOS_APP_IDS", raising=False)
    assert client.get("/.well-known/apple-app-site-association").status_code == 404
    monkeypatch.setenv("MOBILE_IOS_APP_IDS", "975U2ZESBM.net.leagueledger.app")
    aasa = client.get("/.well-known/apple-app-site-association")
    assert aasa.headers["content-type"].startswith("application/json")
    details = aasa.json()["applinks"]["details"][0]
    assert details["appIDs"] == ["975U2ZESBM.net.leagueledger.app"]
    assert {"/": "/teams/*"} in details["components"]
    monkeypatch.setenv("MOBILE_ANDROID_PACKAGE", "net.leagueledger.app")
    monkeypatch.setenv("MOBILE_ANDROID_SHA256", "AA:BB")
    links = client.get("/.well-known/assetlinks.json").json()
    assert links[0]["target"]["package_name"] == "net.leagueledger.app"


# --- wallet link for the app -----------------------------------------------------

def test_wallet_download_token_is_bound_and_expires():
    token = wallet_views.download_token("abc", now=1000.0)
    assert not wallet_views._download_token_ok("abc", token)  # expired long ago
    fresh = wallet_views.download_token("abc")
    assert wallet_views._download_token_ok("abc", fresh)
    assert not wallet_views._download_token_ok("other", fresh)
    assert not wallet_views._download_token_ok("abc", fresh[:-1] + ("0" if fresh[-1] != "0" else "1"))
