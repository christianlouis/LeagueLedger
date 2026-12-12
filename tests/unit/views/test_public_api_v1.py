#!/usr/bin/env python3
"""Public API v1 (#177): tokens, scopes, league pinning, roles and rate limits.

Two leagues A and B, each run by its own pub. Everything of league B that is
not public carries the word "Beta Secret" (drafts, cancelled nights, a hidden
player, e-mail addresses). Tokens of league-A people must never see, create or
change any of it; anonymous callers see exactly the public website data.
"""
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.middleware.authentication import AuthenticationMiddleware
from starlette.middleware.sessions import SessionMiddleware

from app import api_tokens
from app.auth.middleware import SessionAuthBackend
from app.csrf import OriginCheckMiddleware
from app.mcp_server import endpoint as mcp_endpoint
from app.models import (
    ApiRateLimit,
    ApiToken,
    Base,
    Event,
    EventPlayer,
    EventResult,
    League,
    LeagueQuizmaster,
    Pub,
    PubPublican,
    QRCode,
    Season,
    Team,
    User,
)
from app.templates_config import templates
from app.views import api_tokens as api_token_views
from app.views import api_v1, quizmaster

APP_DIR = Path(__file__).resolve().parents[3] / "app"
SECRET = "Beta Secret"
TOKEN = "csrf-test-token"
PAST = datetime(2026, 11, 2, 19, 30)
FUTURE = datetime.combine(date.today() + timedelta(days=12), datetime.min.time()).replace(hour=19, minute=30)


@pytest.fixture()
def factory(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    for name, module in list(sys.modules.items()):
        if (name == "app" or name.startswith("app.")) and hasattr(module, "SessionLocal"):
            monkeypatch.setattr(module, "SessionLocal", session_factory)
    monkeypatch.setitem(templates.env.globals, "is_quizmaster", lambda user_id: False)
    monkeypatch.delenv("API_RATE_LIMIT_ANONYMOUS", raising=False)
    monkeypatch.delenv("API_RATE_LIMIT_TOKEN", raising=False)
    return session_factory


def build_app(session_factory) -> FastAPI:
    app = FastAPI()
    app.add_middleware(AuthenticationMiddleware, backend=SessionAuthBackend())
    app.add_middleware(SessionMiddleware, secret_key="test-secret")
    app.mount("/static", StaticFiles(directory=str(APP_DIR / "static")), name="static")
    app.add_middleware(OriginCheckMiddleware, trusted_origins=["http://testserver"],
                       exempt_paths=("/mcp",), exempt_prefixes=("/api/v1/", "/mcp/"))
    app.include_router(api_v1.router, prefix="/api/v1")
    app.include_router(api_token_views.router, prefix="/settings/api-tokens")
    app.include_router(quizmaster.router, prefix="/quizmaster")
    app.router.add_route("/mcp", mcp_endpoint, methods=["GET", "POST", "DELETE"])

    @app.get("/_test/login/{user_id}")
    async def _login(request: Request, user_id: int):
        request.session["user_id"] = user_id
        request.session[quizmaster.CSRF_SESSION_KEY] = TOKEN
        return {"ok": True}

    return app


def _side(db, key: str, label: str) -> dict:
    pub = Pub(name=f"Pub {label}", slug=f"pub-{key}")
    db.add(pub)
    db.flush()
    league = League(name=f"Liga {label}", slug=f"liga-{key}", is_active=True, pub_id=pub.id)
    db.add(league)
    db.flush()
    prefix = SECRET if key == "b" else f"{label} Visible"
    db.add(Season(league_id=league.id, name="2026", start_date=date(2026, 1, 1), end_date=date(2027, 12, 31)))
    team1 = Team(name=f"{label} Team One", league_id=league.id, is_active=True, is_public=True)
    team2 = Team(name=f"{label} Team Two", league_id=league.id, is_active=True, is_public=True)
    db.add_all([team1, team2])
    db.flush()

    def night(name, status, when, with_results=True):
        event = Event(name=name, league_id=league.id, location=pub.name, event_date=when, source="manual",
                      status=status)
        db.add(event)
        db.flush()
        if with_results:
            db.add(EventResult(event_id=event.id, team_id=team1.id, points=40, rank=1))
            db.add(EventResult(event_id=event.id, team_id=team2.id, points=30, rank=2))
        return event

    published = night(f"{label} Night", "published", PAST)
    draft = night(f"{prefix} Draft", "draft", PAST + timedelta(days=7))
    cancelled = night(f"{prefix} Cancelled", "cancelled", PAST + timedelta(days=14), with_results=False)
    planned = night(f"{label} Planned", "planned", FUTURE, with_results=False)
    return {"pub": pub, "league": league, "team1": team1, "team2": team2, "published": published,
            "draft": draft, "cancelled": cancelled, "planned": planned}


@pytest.fixture()
def world(factory):
    db = factory()
    a = _side(db, "a", "Alpha")
    b = _side(db, "b", "Beta")

    def user(name, **extra):
        row = User(username=name, email=f"{name}@example.com", hashed_password="x", is_active=True,
                   is_verified=True, **extra)
        db.add(row)
        db.flush()
        return row

    users = {name: user(name) for name in ("qm_a", "qm_b", "pub_a", "outsider", "hidden")}
    users["admin"] = user("boss", is_admin=True)
    users["hidden"].chosen_display_name = f"{SECRET} Hidden"
    users["hidden"].privacy_settings = {"points": "private"}
    db.add_all([
        LeagueQuizmaster(league_id=a["league"].id, user_id=users["qm_a"].id, venue=a["pub"].name),
        LeagueQuizmaster(league_id=b["league"].id, user_id=users["qm_b"].id, venue=b["pub"].name),
        PubPublican(pub_id=a["pub"].id, user_id=users["pub_a"].id),
        # B's published night: one hidden account and one typed-in full name.
        EventPlayer(event_id=b["published"].id, team_id=b["team1"].id, user_id=users["hidden"].id,
                    name=f"{SECRET} Hidden", name_key="hidden"),
        EventPlayer(event_id=b["published"].id, team_id=b["team1"].id, name="Anna Maria Müller",
                    name_key="anna maria muller"),
    ])
    db.flush()

    def token(user_key, scope="read", league=None, **extra):
        row, value = api_tokens.create_token(db, users[user_key], f"{user_key} {scope}", scope=scope,
                                             league_id=league.id if league is not None else None)
        for field, value_ in extra.items():
            setattr(row, field, value_)
        return value

    tokens = {
        "qm_a_read": token("qm_a"),
        "qm_a_write": token("qm_a", "write"),
        "pub_a_write": token("pub_a", "write"),
        "outsider_write": token("outsider", "write"),
        "admin_pinned_a": token("admin", "write", league=a["league"]),
        "qm_b_write": token("qm_b", "write"),
        "revoked": token("qm_a", "write", revoked_at=datetime(2026, 1, 1)),
        "expired": token("qm_a", "write", expires_at=datetime(2020, 1, 1)),
        "hidden_user": token("hidden"),
    }
    db.commit()
    data = {
        "a": {k: getattr(v, "id", v) for k, v in a.items()},
        "b": {k: getattr(v, "id", v) for k, v in b.items()},
        "users": {k: v.id for k, v in users.items()},
        "tokens": tokens,
    }
    db.close()
    return data


@pytest.fixture()
def client(factory, world):
    with TestClient(build_app(factory), follow_redirects=False) as test_client:
        yield test_client


def bearer(value: str) -> dict:
    return {"Authorization": f"Bearer {value}"}


def login(client, user_id):
    client.cookies.clear()
    client.headers["Origin"] = "http://testserver"  # same-origin form posts pass the CSRF origin check
    assert client.get(f"/_test/login/{user_id}").status_code == 200


def count(factory, model, **filters) -> int:
    db = factory()
    try:
        return db.query(model).filter_by(**filters).count()
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# Anonymous: exactly the public website data
# --------------------------------------------------------------------------- #

def test_anonymous_reads_public_leagues_tables_and_nights(client, world):
    response = client.get("/api/v1/leagues")
    assert response.status_code == 200
    assert [league["slug"] for league in response.json()["leagues"]] == ["liga-a", "liga-b"]
    assert response.headers["Access-Control-Allow-Origin"] == "*"
    assert int(response.headers["X-RateLimit-Limit"]) == api_tokens.DEFAULT_ANONYMOUS_LIMIT

    table = client.get("/api/v1/leagues/liga-b/standings").json()
    assert [team["name"] for team in table["teams"]] == ["Beta Team One", "Beta Team Two"]
    names = [player["name"] for player in table["players"]]
    assert "Anna M." in names
    assert SECRET not in response.text + str(table)

    nights = client.get("/api/v1/leagues/liga-b/nights?results=true").json()
    assert [night["name"] for night in nights["nights"]] == ["Beta Night"]
    assert nights["nights"][0]["results"][0]["team"]["name"] == "Beta Team One"
    planned = client.get("/api/v1/leagues/liga-b/nights?status=planned").json()["nights"]
    assert [night["name"] for night in planned] == ["Beta Planned"]
    assert client.get(f"/api/v1/nights/{world['b']['published']}").status_code == 200


def test_anonymous_never_sees_drafts_cancelled_nights_or_hidden_players(client, world):
    for status in ("draft", "cancelled"):
        response = client.get(f"/api/v1/leagues/liga-b/nights?status={status}")
        assert response.status_code == 401
    for night in ("draft", "cancelled"):
        response = client.get(f"/api/v1/nights/{world['b'][night]}")
        assert response.status_code == 404
        assert SECRET not in response.text
    team = client.get(f"/api/v1/teams/{world['b']['team1']}")
    assert team.status_code == 200
    assert SECRET not in team.text and "@example.com" not in team.text
    assert client.get("/api/v1/me").status_code == 401


def test_unknown_or_group_leagues_are_404(client, factory):
    db = factory()
    db.add(League(name="Group", slug="group", is_active=True, pub_group_id=None))
    db.add(League(name="Archived", slug="archived", is_active=False))
    db.commit()
    db.close()
    assert client.get("/api/v1/leagues/archived").status_code == 404
    assert client.get("/api/v1/leagues/nope/standings").json() == {"error": "unknown_league"}


# --------------------------------------------------------------------------- #
# Tokens: authentication
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("key, code", [("revoked", "token_revoked"), ("expired", "token_expired")])
def test_revoked_and_expired_tokens_are_refused_not_downgraded(client, world, key, code):
    response = client.get("/api/v1/leagues", headers=bearer(world["tokens"][key]))
    assert response.status_code == 401
    assert response.json() == {"error": code}
    assert "Bearer" in response.headers["WWW-Authenticate"]


@pytest.mark.parametrize("header", ["Bearer llp_doesnotexist", "Bearer not-a-token", "Basic abc", "Bearer"])
def test_invalid_credentials_are_refused(client, header):
    assert client.get("/api/v1/leagues", headers={"Authorization": header}).status_code == 401


def test_deactivated_user_loses_every_token(client, factory, world):
    db = factory()
    db.get(User, world["users"]["qm_a"]).is_active = False
    db.commit()
    db.close()
    response = client.get("/api/v1/me", headers=bearer(world["tokens"]["qm_a_read"]))
    assert response.status_code == 401 and response.json()["error"] == "user_inactive"


def test_only_the_hash_is_stored_and_last_use_is_recorded(client, factory, world):
    value = world["tokens"]["qm_a_read"]
    db = factory()
    rows = db.query(ApiToken).all()
    assert all(value not in (row.token_hash, row.token_prefix, row.name) for row in rows)
    row = db.query(ApiToken).filter_by(token_hash=api_tokens.hash_token(value)).one()
    assert row.last_used_at is None
    db.close()
    me = client.get("/api/v1/me", headers=bearer(value))
    assert me.status_code == 200
    assert me.json()["token"]["scopes"] == ["read"]
    assert me.json()["user"]["name"] == "qm_a"
    assert "@" not in me.text
    db = factory()
    assert db.query(ApiToken).filter_by(token_hash=api_tokens.hash_token(value)).one().last_used_at is not None
    db.close()


# --------------------------------------------------------------------------- #
# Tokens: reading
# --------------------------------------------------------------------------- #

def test_quizmaster_token_sees_own_drafts_but_not_other_leagues(client, world):
    headers = bearer(world["tokens"]["qm_a_read"])
    own = client.get("/api/v1/leagues/liga-a/nights?status=draft", headers=headers).json()
    assert [night["id"] for night in own["nights"]] == [world["a"]["draft"]]
    assert client.get(f"/api/v1/nights/{world['a']['draft']}", headers=headers).status_code == 200

    other = client.get("/api/v1/leagues/liga-b/nights?status=draft", headers=headers)
    assert other.status_code == 200 and other.json()["nights"] == [] and other.json()["total"] == 0
    cancelled = client.get("/api/v1/leagues/liga-b/nights?status=cancelled", headers=headers)
    assert cancelled.json()["nights"] == []
    for night in ("draft", "cancelled"):
        response = client.get(f"/api/v1/nights/{world['b'][night]}", headers=headers)
        assert response.status_code == 404 and SECRET not in response.text
    # Public data of league B stays readable with an unpinned token, like on the website.
    assert client.get("/api/v1/leagues/liga-b/standings", headers=headers).status_code == 200
    assert "Access-Control-Allow-Origin" not in client.get("/api/v1/leagues", headers=headers).headers


def test_league_pinned_token_reads_nothing_of_another_league(client, world):
    headers = bearer(world["tokens"]["admin_pinned_a"])
    leagues = client.get("/api/v1/leagues", headers=headers).json()["leagues"]
    assert [league["slug"] for league in leagues] == ["liga-a"]
    b = world["b"]
    for path in ("/api/v1/leagues/liga-b", "/api/v1/leagues/liga-b/standings", "/api/v1/leagues/liga-b/nights",
                 "/api/v1/leagues/liga-b/teams", "/api/v1/leagues/liga-b/seasons",
                 f"/api/v1/nights/{b['published']}", f"/api/v1/nights/{b['draft']}", f"/api/v1/teams/{b['team1']}"):
        response = client.get(path, headers=headers)
        assert response.status_code == 403, path
        assert response.json()["error"] == "league_not_in_token_scope"
        assert SECRET not in response.text
    # Admin rights apply inside the pinned league.
    drafts = client.get("/api/v1/leagues/liga-a/nights?status=draft", headers=headers).json()["nights"]
    assert [night["id"] for night in drafts] == [world["a"]["draft"]]


def test_hidden_players_stay_hidden_for_every_token(client, world):
    for key in ("qm_b_write", "hidden_user", "admin_pinned_a"):
        response = client.get("/api/v1/leagues/liga-b/standings", headers=bearer(world["tokens"][key]))
        assert SECRET not in response.text


# --------------------------------------------------------------------------- #
# Tokens: writing
# --------------------------------------------------------------------------- #

NIGHT = {"venue": "Pub Beta", "date": (date.today() + timedelta(days=30)).isoformat(), "time": "20:00",
         "name": "API Night"}


def test_write_needs_a_token_with_write_scope(client, factory, world):
    before = count(factory, Event)
    assert client.post("/api/v1/leagues/liga-a/nights", json={**NIGHT, "venue": "Pub Alpha"}).status_code == 401
    response = client.post("/api/v1/leagues/liga-a/nights", json={**NIGHT, "venue": "Pub Alpha"},
                           headers=bearer(world["tokens"]["qm_a_read"]))
    assert response.status_code == 403 and response.json()["error"] == "insufficient_scope"
    assert client.post("/api/v1/leagues/liga-a/nights", json={"bad": 1}).status_code == 401
    assert count(factory, Event) == before


@pytest.mark.parametrize("token_key, league, venue, error", [
    ("qm_a_write", "liga-b", "Pub Beta", "forbidden"),         # role in A only
    ("qm_a_write", "liga-a", "Pub Beta", "forbidden"),         # B's venue smuggled into A
    ("pub_a_write", "liga-b", "Pub Beta", "forbidden"),
    ("outsider_write", "liga-a", "Pub Alpha", "forbidden"),    # no role at all
    ("admin_pinned_a", "liga-b", "Pub Beta", "league_not_in_token_scope"),
])
def test_write_outside_the_users_role_or_token_league_is_refused(client, factory, world, token_key, league, venue,
                                                                 error):
    before = count(factory, Event)
    response = client.post(f"/api/v1/leagues/{league}/nights", json={**NIGHT, "venue": venue},
                           headers=bearer(world["tokens"][token_key]))
    assert response.status_code == 403
    assert response.json()["error"] == error
    assert count(factory, Event) == before


def test_quizmaster_plans_a_night_in_own_league(client, factory, world):
    headers = bearer(world["tokens"]["qm_a_write"])
    payload = {**NIGHT, "venue": "pub  alpha"}
    response = client.post("/api/v1/leagues/liga-a/nights", json=payload, headers=headers)
    assert response.status_code == 201, response.text
    night = response.json()
    assert night["status"] == "planned" and night["time"] == "20:00" and night["league"] == "liga-a"
    again = client.post("/api/v1/leagues/liga-a/nights", json=payload, headers=headers)
    assert again.status_code == 409
    past = client.post("/api/v1/leagues/liga-a/nights", json={**payload, "date": "2020-01-01"}, headers=headers)
    assert past.status_code == 422
    invalid = client.post("/api/v1/leagues/liga-a/nights", json={"venue": "x"}, headers=headers)
    assert invalid.status_code == 422 and invalid.json()["error"] == "invalid_payload"
    # Publicans of the pub may plan too.
    other_day = {**payload, "date": (date.today() + timedelta(days=31)).isoformat()}
    response = client.post("/api/v1/leagues/liga-a/nights", json=other_day,
                           headers=bearer(world["tokens"]["pub_a_write"]))
    assert response.status_code == 201


def test_winner_cards_only_for_nights_the_user_runs(client, factory, world):
    before = count(factory, QRCode)
    for night in ("published", "draft"):
        response = client.post(f"/api/v1/nights/{world['b'][night]}/winner-cards",
                               headers=bearer(world["tokens"]["qm_a_write"]))
        assert response.status_code in (403, 404)
        assert SECRET not in response.text
    response = client.post(f"/api/v1/nights/{world['a']['published']}/winner-cards",
                           headers=bearer(world["tokens"]["qm_a_read"]))
    assert response.status_code == 403
    assert count(factory, QRCode) == before

    response = client.post(f"/api/v1/nights/{world['a']['published']}/winner-cards",
                           headers=bearer(world["tokens"]["qm_a_write"]))
    assert response.status_code == 200
    cards = response.json()["cards"]
    assert [card["prize"] for card in cards] == ["first", "second", "third", "estimate"]
    assert all(card["redeem_url"].endswith(card["code"]) for card in cards)
    again = client.post(f"/api/v1/nights/{world['a']['published']}/winner-cards",
                        headers=bearer(world["tokens"]["qm_a_write"]))
    assert [card["code"] for card in again.json()["cards"]] == [card["code"] for card in cards]


def test_session_cookie_grants_nothing_on_the_api_and_is_not_csrf_blocked(client, factory, world):
    login(client, world["users"]["qm_a"])
    response = client.post("/api/v1/leagues/liga-a/nights", json={**NIGHT, "venue": "Pub Alpha"},
                           headers={"Origin": "https://evil.example"})
    # Not the CSRF middleware's plain-text 403: the API itself asks for a token.
    assert response.status_code == 401 and response.json()["error"] == "authentication_required"
    response = client.get("/api/v1/leagues/liga-a/nights?status=draft")
    assert response.status_code == 401


# --------------------------------------------------------------------------- #
# Rate limits
# --------------------------------------------------------------------------- #

def test_rate_limit_per_ip_and_per_token(client, factory, world, monkeypatch):
    monkeypatch.setenv("API_RATE_LIMIT_ANONYMOUS", "3")
    monkeypatch.setenv("API_RATE_LIMIT_TOKEN", "2")
    statuses = [client.get("/api/v1/leagues").status_code for _ in range(4)]
    assert statuses == [200, 200, 200, 429]
    limited = client.get("/api/v1/leagues")
    assert limited.json() == {"error": "rate_limited"}
    assert int(limited.headers["Retry-After"]) >= 1
    # A token has its own bucket.
    headers = bearer(world["tokens"]["qm_a_read"])
    assert [client.get("/api/v1/leagues", headers=headers).status_code for _ in range(3)] == [200, 200, 429]


def test_rate_counter_is_shared_and_old_windows_are_pruned(factory):
    db = factory()
    now = datetime(2026, 12, 12, 10, 0, 30)
    db.add(ApiRateLimit(bucket="ip:old", window_start=datetime(2026, 12, 12, 9, 0), count=5))
    db.commit()
    first = api_tokens.hit(db, "ip:1.2.3.4", 2, now=now)
    second = api_tokens.hit(db, "ip:1.2.3.4", 2, now=now + timedelta(seconds=10))
    third = api_tokens.hit(db, "ip:1.2.3.4", 2, now=now + timedelta(seconds=20))
    assert (first.allowed, second.allowed, third.allowed) == (True, True, False)
    assert third.headers()["Retry-After"] == "10"
    assert db.query(ApiRateLimit).filter_by(bucket="ip:old").count() == 0
    assert api_tokens.hit(db, "ip:1.2.3.4", 2, now=now + timedelta(minutes=1)).allowed
    db.close()


# --------------------------------------------------------------------------- #
# Settings page
# --------------------------------------------------------------------------- #

def test_settings_page_creates_token_shown_once_and_revokes(client, factory, world):
    user_id = world["users"]["outsider"]
    login(client, user_id)
    response = client.post("/settings/api-tokens", data={"csrf_token": TOKEN, "name": "Claude", "scope": "write",
                                                          "league_id": str(world["a"]["league"]),
                                                          "expires_in_days": "90"})
    assert response.status_code == 201
    assert response.headers["Cache-Control"] == "no-store"
    db = factory()
    token = db.query(ApiToken).filter_by(user_id=user_id, name="Claude").one()
    assert token.scopes == "read,write" and token.league_id == world["a"]["league"]
    assert token.expires_at is not None
    token_id, prefix = token.id, token.token_prefix
    db.close()
    marker = 'value="' + prefix
    assert marker in response.text
    value = response.text.split(marker, 1)[1].split('"', 1)[0]
    plain = prefix + value
    assert api_tokens.hash_token(plain) == token.token_hash
    page = client.get("/settings/api-tokens")
    assert page.status_code == 200 and plain not in page.text and prefix in page.text

    assert client.get("/api/v1/me", headers=bearer(plain)).status_code == 200
    assert client.post(f"/settings/api-tokens/{token_id}/revoke", data={"csrf_token": TOKEN}).status_code == 303
    assert client.get("/api/v1/me", headers=bearer(plain)).json()["error"] == "token_revoked"


def test_settings_page_needs_login_csrf_and_own_tokens(client, factory, world):
    client.cookies.clear()
    assert client.get("/settings/api-tokens").status_code == 303
    login(client, world["users"]["outsider"])
    before = count(factory, ApiToken)
    response = client.post("/settings/api-tokens", data={"csrf_token": "wrong", "name": "x", "scope": "read"})
    assert response.status_code == 403
    assert count(factory, ApiToken) == before
    # Revoking someone else's token does nothing.
    db = factory()
    victim = db.query(ApiToken).filter_by(user_id=world["users"]["qm_a"], revoked_at=None).first()
    victim_id = victim.id
    db.close()
    assert client.post(f"/settings/api-tokens/{victim_id}/revoke", data={"csrf_token": TOKEN}).status_code == 404
    db = factory()
    assert db.get(ApiToken, victim_id).revoked_at is None
    db.close()
    # A cross-site form post is stopped by the origin check before anything happens.
    response = client.post("/settings/api-tokens", data={"csrf_token": TOKEN, "name": "x", "scope": "read"},
                           headers={"Origin": "https://evil.example"})
    assert response.status_code == 403 and count(factory, ApiToken) == before


def test_settings_page_rejects_bad_input(client, factory, world):
    login(client, world["users"]["outsider"])
    for data in ({"name": "", "scope": "read"}, {"name": "x", "scope": "admin"},
                 {"name": "x", "scope": "read", "league_id": "999"},
                 {"name": "x", "scope": "read", "expires_in_days": "7"}):
        assert client.post("/settings/api-tokens", data={"csrf_token": TOKEN, **data}).status_code == 400
