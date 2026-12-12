"""End-to-end checks for the security fixes (QR authz, admin links, redemption,
CSRF/CORS, open redirect, first-admin bootstrap) against an in-memory SQLite DB."""
import base64
import json
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from itsdangerous import TimestampSigner
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.auth.middleware as auth_middleware
import app.db as app_db
import app.db_init as db_init
from app import main, redemptions
from app.models import Base, Event, League, QRCode, QRRedemption, QRSet, SystemSettings, Team, TeamMembership, User
from app.security import get_password_hash
from app.views import admin as admin_view
from app.views import auth as auth_view
from app.views import leaderboard as leaderboard_view
from app.views import qr as qr_view
from app.views import redeem as redeem_view

ORIGIN = "http://testserver"


@pytest.fixture()
def db_factory(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    for module in (app_db, auth_middleware, qr_view, redeem_view, db_init, admin_view, leaderboard_view):
        monkeypatch.setattr(module, "SessionLocal", factory)

    def override_get_db():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    for dep in (app_db.get_db, qr_view.get_db, redeem_view.get_db, admin_view.get_db, leaderboard_view.get_db):
        main.app.dependency_overrides[dep] = override_get_db
    redeem_view.lookup_limiter.reset()
    redeem_view.redeem_limiter.reset()
    for limiter in (auth_view.login_ip_limiter, auth_view.login_account_limiter, auth_view.mail_limiter):
        limiter.reset()
    yield factory
    main.app.dependency_overrides.clear()
    engine.dispose()


@pytest.fixture()
def client(db_factory):
    # No context manager: skip the startup hook that would dial MySQL.
    return TestClient(main.app, follow_redirects=False)


@pytest.fixture()
def data(db_factory):
    db = db_factory()
    league = League(name="Rover", slug="rover")
    other_league = League(name="Other", slug="other")
    db.add_all([league, other_league])
    db.commit()
    admin = User(username="boss", email="boss@example.com", hashed_password=get_password_hash("correct horse battery"),
                 is_admin=True, is_verified=True, is_active=True)
    player = User(username="player", email="player@example.com", hashed_password=get_password_hash("player-password-1"),
                  is_verified=True, is_active=True)
    db.add_all([admin, player])
    db.commit()
    team = Team(name="Quizzards", league_id=league.id)
    db.add(team)
    db.commit()
    db.add(TeamMembership(user_id=player.id, team_id=team.id))
    qr_set = QRSet(name="Week 1", league_id=league.id)
    db.add(qr_set)
    db.commit()
    code = QRCode(code="single-use-code-abcdefghijklmnopqrstuvwxyz", points=10, league_id=league.id, qr_set_id=qr_set.id)
    foreign_event = Event(name="Elsewhere", league_id=other_league.id, event_date=datetime.now())
    db.add_all([code, foreign_event])
    db.commit()
    ids = dict(admin=admin.id, player=player.id, team=team.id, set=qr_set.id, league=league.id,
               code=code.code, foreign_event=foreign_event.id)
    db.close()
    return ids


ADMIN_CSRF = "admin-csrf-test-token"


def login(client, user_id):
    """Forge a Starlette session cookie for ``user_id`` (with a known admin CSRF token)."""
    payload = base64.b64encode(json.dumps({"user_id": user_id, "admin_csrf_token": ADMIN_CSRF}).encode())
    cookie = TimestampSigner(main.SECRET_KEY).sign(payload).decode()
    client.cookies.set("session", cookie)


# --- 1. QR generation requires an admin -------------------------------------------------

@pytest.mark.parametrize(
    "method,path",
    [
        ("get", "/qr/"),
        ("post", "/qr/generate/1000"),
        ("post", "/qr/sets"),
        ("get", "/qr/sets/1"),
        ("post", "/qr/sets/1/codes"),
        ("get", "/qr/sets/1/pdf"),
        ("get", "/qr/sets/1/generate-admin"),
        ("get", "/qr/admin-link/admin-1-deadbeef"),
        ("post", "/qr/admin-link/admin-1-deadbeef"),
    ],
)
def test_qr_management_rejects_anonymous_and_non_admins(client, data, db_factory, method, path):
    kwargs = {"headers": {"Origin": ORIGIN}} if method == "post" else {}
    assert getattr(client, method)(path, **kwargs).status_code == 401
    login(client, data["player"])
    assert getattr(client, method)(path, **kwargs).status_code == 403
    db = db_factory()
    assert db.query(QRCode).count() == 1  # nothing was minted
    db.close()


def test_admin_can_generate_unguessable_code(client, data, db_factory):
    login(client, data["admin"])
    resp = client.post(f"/qr/generate/5?league_id={data['league']}", data={"csrf_token": ADMIN_CSRF},
                       headers={"Origin": ORIGIN})
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/png"
    db = db_factory()
    new = db.query(QRCode).filter(QRCode.code != data["code"]).one()
    assert len(new.code) >= 43  # 256-bit token_urlsafe
    db.close()


def test_qr_generation_needs_post_with_csrf_token(client, data, db_factory):
    """Minting a code changes data: a GET (image tag, link) or a forged POST without
    the admin's token must not create one."""
    login(client, data["admin"])
    assert client.get(f"/qr/generate/5?league_id={data['league']}").status_code == 405
    assert client.post(f"/qr/generate/5?league_id={data['league']}", headers={"Origin": ORIGIN}).status_code == 403
    assert client.post(f"/qr/generate/5?league_id={data['league']}", data={"csrf_token": "wrong"},
                       headers={"Origin": ORIGIN}).status_code == 403
    db = db_factory()
    assert db.query(QRCode).count() == 1  # nothing was minted
    db.close()


def test_public_qr_image_route_still_works(client):
    assert client.get("/qr/code/anything").status_code == 200


# --- 2. Admin link codes are verified ---------------------------------------------------

def test_forged_admin_link_is_rejected(client, data):
    login(client, data["admin"])
    forged = f"admin-{data['set']}-{'0' * 64}"
    assert client.get(f"/qr/admin-link/{forged}").status_code == 403
    resp = client.post(f"/qr/admin-link/{forged}", data={"new_event_name": "x"}, headers={"Origin": ORIGIN})
    assert resp.status_code == 403


def test_signed_admin_link_creates_event_without_nameerror(client, data, db_factory):
    login(client, data["admin"])
    code = qr_view.make_admin_code(data["set"])
    assert client.get(f"/qr/admin-link/{code}").status_code == 200
    resp = client.post(f"/qr/admin-link/{code}", data={"new_event_name": "Quiz Night"}, headers={"Origin": ORIGIN})
    assert resp.status_code == 200, resp.text
    db = db_factory()
    event = db.query(Event).filter(Event.name == "Quiz Night").one()
    assert event.league_id == data["league"]
    assert db.query(QRCode).filter(QRCode.code == data["code"]).one().event_id == event.id
    db.close()


def test_admin_link_refuses_event_from_other_league(client, data):
    login(client, data["admin"])
    code = qr_view.make_admin_code(data["set"])
    resp = client.post(f"/qr/admin-link/{code}", data={"event_id": str(data["foreign_event"])}, headers={"Origin": ORIGIN})
    assert resp.status_code == 400


def test_admin_code_for_one_set_does_not_unlock_another(client, data):
    login(client, data["admin"])
    signature = qr_view.make_admin_code(data["set"]).split("-")[2]
    assert client.get(f"/qr/admin-link/admin-{data['set'] + 1}-{signature}").status_code == 403


# --- Redemption -------------------------------------------------------------------------

def test_redeem_requires_login(client, data, db_factory):
    resp = client.post(f"/redeem/apply/{data['code']}", data={"team_id": str(data["team"])})
    assert resp.status_code == 401
    db = db_factory()
    assert not db.query(QRCode).filter(QRCode.code == data["code"]).one().used
    db.close()


def test_single_use_code_can_only_be_redeemed_once(client, data, db_factory):
    login(client, data["player"])
    first = client.post(f"/redeem/apply/{data['code']}", data={"team_id": str(data["team"])}, headers={"Origin": ORIGIN})
    assert first.status_code == 200
    second = client.post(f"/redeem/apply/{data['code']}", data={"team_id": str(data["team"])}, headers={"Origin": ORIGIN})
    assert "schon eingelöst" in second.text  # German by default (#216)
    db = db_factory()
    code = db.query(QRCode).filter(QRCode.code == data["code"]).one()
    assert code.used and code.redeemed_at_team == data["team"] and code.redeemed_by == data["player"]
    db.close()


def test_atomic_claim_loses_when_code_was_taken_meanwhile(data, db_factory):
    """A parallel scan redeems the code after this request loaded it."""
    setup = db_factory()
    rival = User(username="rival", email="rival@example.com", is_verified=True, is_active=True)
    rival_team = Team(name="Rivals", league_id=data["league"])
    setup.add_all([rival, rival_team])
    setup.commit()
    rival_ids = (rival.id, rival_team.id)
    setup.close()

    request_session = db_factory()
    stale = request_session.query(QRCode).filter(QRCode.code == data["code"]).one()
    assert not stale.used

    other = db_factory()
    fresh = other.query(QRCode).filter(QRCode.code == data["code"]).one()
    redemptions.redeem(other, fresh, user_id=rival_ids[0], team_id=rival_ids[1], league_id=data["league"])
    other.commit()
    other.close()

    with pytest.raises(redemptions.RedemptionRefused):
        redemptions.redeem(request_session, stale, user_id=data["player"], team_id=data["team"], league_id=data["league"])
    request_session.close()

    check = db_factory()
    assert check.query(QRRedemption).count() == 1
    check.close()


def test_redeem_is_rate_limited(client, data):
    login(client, data["player"])
    statuses = [
        client.post("/redeem/apply/does-not-exist", data={"team_id": str(data["team"])}, headers={"Origin": ORIGIN}).status_code
        for _ in range(redeem_view.redeem_limiter.max_requests + 1)
    ]
    assert statuses[-1] == 429
    assert 429 not in statuses[:-1]


def test_scan_page_is_not_shadowed_by_code_route(client):
    resp = client.get("/redeem/scan")
    assert resp.status_code == 200
    assert "Invalid Code" not in resp.text


# --- 4. CORS + CSRF ---------------------------------------------------------------------

def test_cors_does_not_reflect_foreign_origins(client):
    resp = client.options(
        "/redeem/manual",
        headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"},
    )
    assert resp.headers.get("access-control-allow-origin") is None


def test_cors_allows_configured_base_origin(client):
    resp = client.options(
        "/redeem/manual",
        headers={"Origin": ORIGIN, "Access-Control-Request-Method": "POST"},
    )
    assert resp.headers.get("access-control-allow-origin") == ORIGIN


def test_cross_site_post_with_session_is_blocked(client, data, db_factory):
    login(client, data["player"])
    resp = client.post(f"/redeem/apply/{data['code']}", data={"team_id": str(data["team"])},
                       headers={"Origin": "https://evil.example"})
    assert resp.status_code == 403
    resp = client.post(f"/redeem/apply/{data['code']}", data={"team_id": str(data["team"])},
                       headers={"Referer": "https://evil.example/page"})
    assert resp.status_code == 403
    db = db_factory()
    assert not db.query(QRCode).filter(QRCode.code == data["code"]).one().used
    db.close()


def test_post_with_session_but_without_origin_or_referer_is_blocked(client, data):
    login(client, data["player"])
    resp = client.post(f"/redeem/apply/{data['code']}", data={"team_id": str(data["team"])})
    assert resp.status_code == 403


def test_same_origin_referer_is_accepted(client, data):
    login(client, data["player"])
    resp = client.post(f"/redeem/apply/{data['code']}", data={"team_id": str(data["team"])},
                       headers={"Referer": f"{ORIGIN}/redeem/{data['code']}"})
    assert resp.status_code == 200


# --- 6. Open redirect -------------------------------------------------------------------

@pytest.mark.parametrize("target,expected", [
    ("https://evil.example/phish", "/quizmaster/"),
    ("//evil.example", "/quizmaster/"),
    ("/teams", "/teams"),
])
def test_login_next_only_allows_relative_paths(client, data, target, expected):
    resp = client.post(
        "/auth/login",
        params={"next": target},
        data={"username": "boss", "password": "correct horse battery"},
        headers={"Origin": ORIGIN},
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == expected


@pytest.mark.parametrize("login_name", ["BOSS", "Boss@Example.COM"])
def test_login_ignores_case_of_username_and_email(client, data, login_name):
    """MySQL's collation made this case-insensitive; PostgreSQL needs lower() (#183)."""
    resp = client.post(
        "/auth/login",
        data={"username": login_name, "password": "correct horse battery"},
        headers={"Origin": ORIGIN},
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/quizmaster/"  # an admin lands at the quizmaster page


def test_login_lands_at_the_next_task_for_each_role(client, data):
    """Players go to their dashboard; quizmasters, publicans and admins to /quizmaster/ (UX guide, principle 2)."""
    resp = client.post("/auth/login", data={"username": "player", "password": "player-password-1"},
                       headers={"Origin": ORIGIN})
    assert resp.status_code == 303 and resp.headers["location"] == "/dashboard"
    client.get("/auth/logout")
    resp = client.post("/auth/login", data={"username": "boss", "password": "correct horse battery"},
                       headers={"Origin": ORIGIN})
    assert resp.status_code == 303 and resp.headers["location"] == "/quizmaster/"


def test_registration_refuses_a_username_that_differs_only_in_case(client, data):
    resp = client.post(
        "/auth/register",
        data={"username": "BOSS", "email": "new@example.com", "password": "a-Long-pass-123!",
              "confirm_password": "a-Long-pass-123!"},
        headers={"Origin": ORIGIN},
    )
    assert "Der Benutzername ist schon vergeben" in resp.text  # "Username already taken"


# --- 3. No default credentials, first admin from env -------------------------------------

def test_fresh_install_without_admin_email_creates_no_account(db_factory, monkeypatch):
    monkeypatch.delenv("ADMIN_EMAIL", raising=False)
    assert db_init.bootstrap_admin() is None
    db = db_factory()
    assert db.query(User).count() == 0
    db.close()


def test_demo_seed_is_opt_in_and_never_in_production(monkeypatch):
    monkeypatch.delenv("LEAGUELEDGER_SEED_DEMO", raising=False)
    monkeypatch.setenv("LEAGUELEDGER_ENV", "development")
    assert not db_init.demo_seed_enabled()
    monkeypatch.setenv("LEAGUELEDGER_SEED_DEMO", "true")
    assert db_init.demo_seed_enabled()
    monkeypatch.setenv("LEAGUELEDGER_ENV", "production")
    assert not db_init.demo_seed_enabled()


def test_bootstrap_creates_admin_with_generated_password(db_factory, monkeypatch, caplog):
    monkeypatch.setenv("ADMIN_EMAIL", "owner@pub.example")
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("ADMIN_USERNAME", raising=False)
    with caplog.at_level("WARNING"):
        user = db_init.bootstrap_admin()
    assert user is not None and user.is_admin and user.username == "owner"
    db = db_factory()
    stored = db.query(User).one()
    assert not db_init.pwd_context.verify("password", stored.hashed_password)
    assert db.query(SystemSettings).one().setup_completed
    db.close()
    assert "generated password" in caplog.text
    # second start: no-op
    assert db_init.bootstrap_admin() is None


def test_bootstrap_promotes_existing_user_and_uses_env_password(db_factory, monkeypatch):
    db = db_factory()
    db.add(User(username="oidcuser", email="owner@pub.example", is_oauth_user=True))
    db.commit()
    db.close()
    monkeypatch.setenv("ADMIN_EMAIL", "owner@pub.example")
    user = db_init.bootstrap_admin()
    assert user.username == "oidcuser" and user.is_admin


def test_bootstrap_rejects_short_env_password(db_factory, monkeypatch):
    monkeypatch.setenv("ADMIN_EMAIL", "owner@pub.example")
    monkeypatch.setenv("ADMIN_PASSWORD", "password")
    assert db_init.bootstrap_admin() is None


def test_setup_elevation_requires_configured_admin_email(client, data, db_factory, monkeypatch):
    db = db_factory()
    db.query(User).filter(User.id == data["admin"]).update({User.is_admin: False})
    db.commit()
    db.close()
    login(client, data["player"])
    monkeypatch.delenv("ADMIN_EMAIL", raising=False)
    assert client.post("/setup/elevate", headers={"Origin": ORIGIN}).status_code == 403
    monkeypatch.setenv("ADMIN_EMAIL", "someone-else@example.com")
    assert client.post("/setup/elevate", headers={"Origin": ORIGIN}).status_code == 403
    monkeypatch.setenv("ADMIN_EMAIL", "Player@Example.com")
    resp = client.post("/setup/elevate", headers={"Origin": ORIGIN})
    assert resp.status_code == 200 and resp.json()["success"]


def test_cancelled_night_cannot_get_qr_codes(client, data, db_factory):
    db = db_factory()
    night = Event(name="Called off", league_id=data["league"], event_date=datetime.now(), status="cancelled")
    open_night = Event(name="On tonight", league_id=data["league"], event_date=datetime.now())
    db.add_all([night, open_night])
    db.commit()
    night_id = night.id
    db.close()
    login(client, data["admin"])
    code = qr_view.make_admin_code(data["set"])
    page = client.get(f"/qr/admin-link/{code}").text
    assert "On tonight" in page and "Called off" not in page
    dashboard = client.get(f"/qr/?league_id={data['league']}").text
    assert "Called off" not in dashboard
    resp = client.post(f"/qr/admin-link/{code}", data={"event_id": str(night_id)}, headers={"Origin": ORIGIN})
    assert resp.status_code == 400
