#!/usr/bin/env python3
"""Installable app, offline scan queue and push opt-in (#181)."""
import base64
import json
import re
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from itsdangerous import TimestampSigner
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.auth.middleware as auth_middleware
import app.db as app_db
from app import main, web_push, winner_cards
from app.models import (
    Base,
    Event,
    EventPlayer,
    League,
    PushSubscription,
    QRCode,
    QRRedemption,
    Team,
    TeamMembership,
    User,
)
from app.quiz_results import ResultRow, replace_results
from app.security_headers import build_csp
from app.templates_config import templates
from app.views import pwa as pwa_view
from app.views import redeem as redeem_view

ORIGIN = "http://testserver"
VAPID = {"VAPID_PUBLIC_KEY": "BPublicKeyForTests", "VAPID_PRIVATE_KEY": "private", "VAPID_SUBJECT": "mailto:ops@example.com"}


@pytest.fixture()
def factory(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    for module in (app_db, auth_middleware, redeem_view):
        monkeypatch.setattr(module, "SessionLocal", session_factory)
    monkeypatch.setitem(templates.env.globals, "is_quizmaster", lambda user_id: False)
    for name in VAPID:
        monkeypatch.delenv(name, raising=False)

    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    for dep in (app_db.get_db, redeem_view.get_db):
        main.app.dependency_overrides[dep] = override_get_db
    redeem_view.lookup_limiter.reset()
    redeem_view.redeem_limiter.reset()
    yield session_factory
    main.app.dependency_overrides.clear()
    engine.dispose()


@pytest.fixture()
def client(factory):
    return TestClient(main.app, follow_redirects=False)


def login(client, user_id):
    payload = base64.b64encode(json.dumps({"user_id": user_id}).encode())
    client.cookies.set("session", TimestampSigner(main.SECRET_KEY).sign(payload).decode())


@pytest.fixture()
def pub(factory):
    """League with two users: amy in one team, bob in two teams."""
    db = factory()
    league = League(name="Irish Rover Quiz League", slug="irish-rover", is_active=True)
    db.add(league)
    db.flush()
    amy = User(username="amy", email="amy@example.com", is_active=True, is_verified=True)
    bob = User(username="bob", email="bob@example.com", is_active=True, is_verified=True)
    bears = Team(name="Quizzly Bears", league_id=league.id, is_active=True)
    nerds = Team(name="Neil's Nerds", league_id=league.id, is_active=True)
    db.add_all([amy, bob, bears, nerds])
    db.flush()
    db.add_all([
        TeamMembership(user_id=amy.id, team_id=bears.id),
        TeamMembership(user_id=bob.id, team_id=bears.id),
        TeamMembership(user_id=bob.id, team_id=nerds.id),
        QRCode(code="BONUS-0001", points=3, league_id=league.id),
        QRCode(code="OLD-0001", points=3, league_id=league.id, expires_at=datetime.now() - timedelta(hours=1)),
        QRCode(code="MULTI-0001", points=1, league_id=league.id, max_uses=5),
    ])
    db.commit()
    ids = {"league": league.id, "amy": amy.id, "bob": bob.id, "bears": bears.id, "nerds": nerds.id}
    db.close()
    return ids


def sync(client, code, **extra):
    return client.post("/redeem/sync", json={"code": code, "scanned_at": "2026-12-12T20:15:00Z", **extra},
                       headers={"Origin": ORIGIN})


# --- manifest, service worker, offline page -----------------------------------------------

def test_manifest_at_root_with_manifest_content_type(client):
    response = client.get("/manifest.webmanifest")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/manifest+json")
    manifest = response.json()
    assert manifest["name"] == "LeagueLedger"
    assert manifest["display"] == "standalone"
    assert manifest["scope"] == "/"
    assert manifest["theme_color"] == "#123c30"  # --kdq-forest
    sizes = {(icon["sizes"], icon.get("purpose", "any")) for icon in manifest["icons"]}
    assert {("192x192", "any"), ("512x512", "any"), ("512x512", "maskable")} <= sizes
    for icon in manifest["icons"]:
        png = client.get(icon["src"])
        assert png.status_code == 200 and png.content.startswith(b"\x89PNG")
    assert manifest["lang"] == "de"
    assert client.get("/manifest.webmanifest?lang=en").json()["lang"] == "en"


def test_old_manifest_path_redirects(client):
    response = client.get("/images/favicon/site.webmanifest")
    assert response.status_code == 301
    assert response.headers["location"] == "/manifest.webmanifest"


def test_pages_link_manifest_theme_and_scripts(client):
    page = client.get("/about")
    assert '<link rel="manifest" href="/manifest.webmanifest">' in page.text
    assert '<meta name="theme-color" content="#123c30">' in page.text
    assert "js/pwa.js" in page.text and "js/scan-queue.js" in page.text
    texts = re.search(r'<script type="application/json" id="pwa-i18n" nonce="[^"]+">(.*?)</script>', page.text, re.S)
    strings = json.loads(texts.group(1))
    assert strings["state_waiting"] == "Wartet auf Verbindung"
    assert strings["n_waiting"] == "%(count)s Scans warten auf Verbindung."


def test_service_worker_served_from_root_versioned_and_uncached(client):
    response = client.get("/sw.js")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/javascript")
    assert response.headers["cache-control"].startswith("no-cache")
    assert response.headers["service-worker-allowed"] == "/"
    body = response.text
    assert "__SW_VERSION__" not in body and "__SHELL_ASSETS__" not in body
    version = re.search(r"var VERSION = '([0-9a-f]{12})';", body)
    assert version
    shell = json.loads(re.search(r"var SHELL_ASSETS = (\[.*?\]);", body).group(1))
    for url in shell:
        assert client.get(url).status_code == 200, url
    pages = json.loads(re.search(r"var SHELL_PAGES = (\[.*?\]);", body).group(1))
    assert pages == ["/offline", "/dashboard/scan"]
    # Pages are cached only as anonymous copies: fetched without cookies.
    assert "credentials: 'omit'" in body


def test_shell_asset_urls_match_the_page_urls(client):
    page = client.get("/dashboard/scan").text
    for url in pwa_view.shell_asset_urls():
        if "?v=" in url:
            assert url in page or "qr-scanner" in url or "html5-qrcode" in url or "tailwind" in url or "styles" in url, url
    assert "/static/js/qr-scanner.js?v=" in page


def test_offline_page_and_scan_shell_are_anonymous(client, pub):
    login(client, pub["amy"])
    offline = client.get("/offline")
    assert offline.status_code == 200
    assert "Du bist offline" in offline.text
    assert "amy" not in offline.text
    assert '<meta name="ll-user-id" content="">' in offline.text
    # Anonymous fetch (what the worker caches) carries no user either.
    anonymous = TestClient(main.app).get("/dashboard/scan")
    assert '<meta name="ll-user-id" content="">' in anonymous.text
    assert 'id="qr-scan"' in anonymous.text and 'id="scan-queue"' in anonymous.text


def test_csp_allows_manifest_and_worker_from_own_origin():
    csp = build_csp("n")
    assert "manifest-src 'self'" in csp
    assert "worker-src 'self'" in csp


# --- offline queue replay: POST /redeem/sync -------------------------------------------------

def test_sync_needs_login(client, pub):
    response = sync(client, "BONUS-0001")
    assert response.status_code == 401
    assert response.json()["status"] == "login_required"


def test_sync_redeems_for_the_only_team_and_is_idempotent(client, factory, pub):
    login(client, pub["amy"])
    first = sync(client, "BONUS-0001", expected_user_id=pub["amy"])
    assert first.status_code == 200
    assert first.json() == {"status": "redeemed", "team": "Quizzly Bears", "points": 3, "achievement": None,
                            "url": "/redeem/BONUS-0001"}
    again = sync(client, "BONUS-0001", expected_user_id=pub["amy"])
    assert again.status_code == 200
    assert again.json() == {"status": "already_redeemed", "team": "Quizzly Bears", "points": 3, "own": True,
                            "url": "/redeem/BONUS-0001"}
    db = factory()
    assert db.query(QRRedemption).filter_by(code="BONUS-0001").count() == 1
    code = db.query(QRCode).filter_by(code="BONUS-0001").one()
    assert code.use_count == 1 and code.redeemed_by == pub["amy"]
    db.close()


def test_sync_after_redeeming_on_the_web_page_is_already_redeemed(client, pub):
    login(client, pub["amy"])
    page = client.post("/redeem/apply/BONUS-0001", data={"team_id": str(pub["bears"])}, headers={"Origin": ORIGIN})
    assert page.status_code == 200
    assert sync(client, "BONUS-0001").json()["status"] == "already_redeemed"


def test_sync_teammate_after_team_redeemed_gets_already_redeemed(client, pub):
    login(client, pub["amy"])
    assert sync(client, "MULTI-0001").json()["status"] == "redeemed"
    login(client, pub["bob"])
    # bob has two teams: the code needs a team choice, it is not booked anywhere.
    answer = sync(client, "MULTI-0001").json()
    assert answer["status"] == "needs_team"
    assert answer["url"] == "/redeem/MULTI-0001"


def test_sync_single_use_code_taken_by_someone_else_is_used_up(client, factory, pub):
    db = factory()
    carl = User(username="carl", email="carl@example.com", is_active=True)
    db.add(carl)
    db.flush()
    lone = Team(name="Lone Wolves", league_id=pub["league"], is_active=True)
    db.add(lone)
    db.flush()
    db.add(TeamMembership(user_id=carl.id, team_id=lone.id))
    db.commit()
    carl_id = carl.id
    db.close()
    login(client, pub["amy"])
    assert sync(client, "BONUS-0001").json()["status"] == "redeemed"
    login(client, carl_id)
    response = sync(client, "BONUS-0001")
    assert response.status_code == 409
    assert response.json()["status"] == "used_up"


def test_sync_refuses_expired_invalid_and_other_users_scans(client, pub):
    login(client, pub["amy"])
    expired = sync(client, "OLD-0001")
    assert expired.status_code == 410 and expired.json()["status"] == "expired"
    invalid = sync(client, "NOPE-0001")
    assert invalid.status_code == 404 and invalid.json()["status"] == "invalid"
    other = sync(client, "BONUS-0001", expected_user_id=pub["bob"])
    assert other.status_code == 409 and other.json()["status"] == "other_user"
    assert sync(client, "x" * 129).json()["status"] == "invalid"
    bad = client.post("/redeem/sync", content=b"not json", headers={"Origin": ORIGIN, "Content-Type": "application/json"})
    assert bad.status_code == 400


def test_sync_is_csrf_protected(client, pub):
    login(client, pub["amy"])
    response = client.post("/redeem/sync", json={"code": "BONUS-0001"}, headers={"Origin": "https://evil.example"})
    assert response.status_code == 403


def test_sync_winner_card_asks_to_open_the_card(client, factory, pub):
    db = factory()
    event = Event(league_id=pub["league"], name="Quiz", location="Irish Rover", event_date=datetime.now(), source="manual")
    db.add(event)
    db.commit()
    cards = {card.prize: card.code for card in winner_cards.ensure_winner_cards(db, event)}
    db.close()
    login(client, pub["amy"])
    answer = sync(client, cards["first"]).json()
    assert answer["status"] == "needs_team"
    assert answer["url"] == f"/redeem/{cards['first']}"


def test_sync_rate_limit_answers_json(client, pub, monkeypatch):
    login(client, pub["amy"])
    monkeypatch.setattr(redeem_view.redeem_limiter, "allow", lambda key: False)
    response = sync(client, "BONUS-0001")
    assert response.status_code == 429 and response.json()["status"] == "rate_limited"


def test_scan_page_redeem_flow_still_works(client, factory, pub):
    login(client, pub["bob"])
    page = client.get("/redeem/BONUS-0001")
    assert page.status_code == 200
    done = client.post("/redeem/apply/BONUS-0001", data={"team_id": str(pub["nerds"])}, headers={"Origin": ORIGIN})
    assert done.status_code == 200
    db = factory()
    assert db.query(QRRedemption).filter_by(code="BONUS-0001", team_id=pub["nerds"]).count() == 1
    db.close()


# --- push --------------------------------------------------------------------------------------

SUBSCRIPTION = {"endpoint": "https://push.example.com/send/abc123",
                "keys": {"p256dh": "B" + "a" * 86, "auth": "c" * 22}}


def test_push_off_without_vapid_keys(client, pub):
    assert client.get("/push/config").json() == {"enabled": False, "public_key": None}
    login(client, pub["amy"])
    response = client.post("/push/subscribe", json={"subscription": SUBSCRIPTION}, headers={"Origin": ORIGIN})
    assert response.status_code == 404
    assert web_push.schedule_night_published(1) is False


def test_push_subscribe_and_unsubscribe(client, factory, pub, monkeypatch):
    for name, value in VAPID.items():
        monkeypatch.setenv(name, value)
    assert client.get("/push/config").json() == {"enabled": True, "public_key": "BPublicKeyForTests"}
    assert client.post("/push/subscribe", json={"subscription": SUBSCRIPTION},
                       headers={"Origin": ORIGIN}).status_code == 401
    login(client, pub["amy"])
    assert client.post("/push/subscribe", json={"subscription": {"endpoint": "http://insecure"}},
                       headers={"Origin": ORIGIN}).status_code == 400
    for _ in range(2):  # re-subscribing the same browser keeps one row
        assert client.post("/push/subscribe", json={"subscription": SUBSCRIPTION},
                           headers={"Origin": ORIGIN}).json() == {"status": "subscribed"}
    db = factory()
    assert db.query(PushSubscription).filter_by(user_id=pub["amy"]).count() == 1
    db.close()
    # Same phone, other account: the subscription follows the login.
    login(client, pub["bob"])
    client.post("/push/subscribe", json={"subscription": SUBSCRIPTION}, headers={"Origin": ORIGIN})
    db = factory()
    assert [row.user_id for row in db.query(PushSubscription)] == [pub["bob"]]
    db.close()
    assert client.post("/push/unsubscribe", json={"endpoint": SUBSCRIPTION["endpoint"]},
                       headers={"Origin": ORIGIN}).json() == {"status": "unsubscribed"}
    db = factory()
    assert db.query(PushSubscription).count() == 0
    db.close()


def test_night_push_reaches_team_members_and_players_and_drops_dead_subscriptions(factory, pub, monkeypatch):
    for name, value in VAPID.items():
        monkeypatch.setenv(name, value)
    db = factory()
    stranger = User(username="zoe", email="zoe@example.com", is_active=True)
    guest = User(username="gus", email="gus@example.com", is_active=True, language="en")
    db.add_all([stranger, guest])
    db.flush()
    league = db.get(League, pub["league"])
    event = Event(league_id=league.id, name="Rover Quiz", location="Irish Rover",
                  event_date=datetime(2026, 12, 10, 20, 0), source="manual")
    db.add(event)
    db.flush()
    replace_results(db, event, league, [ResultRow("Quizzly Bears", 50)])
    db.add(EventPlayer(event_id=event.id, user_id=guest.id, name="gus", name_key="gus", team_id=pub["bears"]))
    for index, user_id in enumerate((pub["amy"], guest.id, stranger.id, pub["bob"])):
        db.add(PushSubscription(user_id=user_id, endpoint=f"https://push.example.com/{index}",
                                endpoint_hash=web_push.endpoint_hash(f"https://push.example.com/{index}"),
                                p256dh="k", auth="a", created_at=datetime.now()))
    db.commit()
    event_id = event.id
    db.close()

    sent = []

    def sender(subscription, payload):
        sent.append((subscription.user_id, json.loads(payload)))

    class Gone(Exception):
        response = SimpleNamespace(status_code=410)

    def sender_with_gone(subscription, payload):
        if subscription.user_id == pub["bob"]:
            raise Gone()
        return sender(subscription, payload)

    count = web_push.notify_night_published(event_id, session_factory=factory, sender=sender_with_gone)
    assert count == 2
    by_user = dict(sent)
    assert set(by_user) == {pub["amy"], guest_id_of(factory, "gus")}
    assert by_user[pub["amy"]]["title"] == "Die Ergebnisse sind online"
    assert by_user[pub["amy"]]["body"].startswith("Rover Quiz am 10.12.2026")
    assert by_user[pub["amy"]]["url"] == f"/leaderboard/nights/{event_id}"
    assert by_user[guest_id_of(factory, "gus")]["title"] == "Results are online"
    db = factory()
    assert db.query(PushSubscription).filter_by(user_id=pub["bob"]).count() == 0  # 410: removed
    assert db.query(PushSubscription).filter_by(user_id=pub["amy"]).one().last_success_at is not None
    db.close()


def guest_id_of(factory, username):
    db = factory()
    try:
        return db.query(User).filter_by(username=username).one().id
    finally:
        db.close()


def test_account_deletion_forgets_push_devices(factory, pub):
    db = factory()
    db.add(PushSubscription(user_id=pub["amy"], endpoint="https://push.example.com/x",
                            endpoint_hash=web_push.endpoint_hash("https://push.example.com/x"),
                            p256dh="k", auth="a", created_at=datetime.now()))
    db.commit()
    web_push.delete_user_subscriptions(db, pub["amy"])
    db.commit()
    assert db.query(PushSubscription).count() == 0
    db.close()
