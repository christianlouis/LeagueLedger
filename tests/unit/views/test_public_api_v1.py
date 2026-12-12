#!/usr/bin/env python3
"""Public API v1 (#177): anonymous reads, API keys, scopes, rate limits, no cross-league leakage."""
import base64
import json
import re
from datetime import date, datetime, time, timedelta

import pytest
from fastapi.testclient import TestClient
from itsdangerous import TimestampSigner
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.auth.middleware as auth_middleware
import app.db as app_db
from app import api_keys, main
from app.models import AdminAudit, ApiKey, Base, Event, League, LeagueQuizmaster, QRCode, User
from app.quiz_results import STATUS_DRAFT, STATUS_PLANNED, ResultRow, replace_results
from app.templates_config import templates
from app.views import api_keys as api_keys_view
from app.views import api_v1

ORIGIN = "http://testserver"


@pytest.fixture()
def factory(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    for module in (app_db, auth_middleware, api_v1, api_keys_view):
        monkeypatch.setattr(module, "SessionLocal", session_factory)
    monkeypatch.setitem(templates.env.globals, "is_quizmaster", lambda user_id: False)

    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    for dep in (app_db.get_db, api_v1.get_db, api_keys_view.get_db):
        main.app.dependency_overrides[dep] = override_get_db
    for limiter in (api_v1.anon_limiter, api_v1.key_limiter, api_v1.bad_key_limiter):
        limiter.reset()
    yield session_factory
    main.app.dependency_overrides.clear()
    engine.dispose()


@pytest.fixture()
def client(factory):
    return TestClient(main.app, follow_redirects=False)


def login(client, user_id):
    client.cookies.clear()  # drop a session cookie the app set for the previous user
    payload = base64.b64encode(json.dumps({"user_id": user_id}).encode())
    client.cookies.set("session", TimestampSigner(main.SECRET_KEY).sign(payload).decode())


@pytest.fixture()
def data(factory):
    """Rover league with a played night, a draft, a trial night and a planned night; plus another league."""
    db = factory()
    rover = League(name="Irish Rover Quiz League", slug="irish-rover", is_active=True)
    other = League(name="Other League", slug="other", is_active=True)
    db.add_all([rover, other])
    db.commit()
    users = [User(username=name, email=f"{name}@example.com", is_active=True, is_verified=True)
             for name in ("ralf", "olga", "vera", "guest")]
    users.append(User(username="admin", email="admin@example.com", is_active=True, is_verified=True, is_admin=True))
    db.add_all(users)
    db.commit()
    ids = {u.username: u.id for u in users}
    db.add(LeagueQuizmaster(league_id=rover.id, user_id=ids["ralf"], venue=None))
    db.add(LeagueQuizmaster(league_id=other.id, user_id=ids["olga"], venue=None))
    db.add(LeagueQuizmaster(league_id=rover.id, user_id=ids["vera"], venue="Irish Rover"))
    last_week = datetime.combine(date.today() - timedelta(days=7), time(20, 0))
    played = Event(league_id=rover.id, name="Quiz", location="Irish Rover", event_date=last_week, source="manual",
                   quizmaster_id=ids["ralf"])
    draft = Event(league_id=rover.id, name="Draft", location="Irish Rover", event_date=last_week - timedelta(days=7),
                  source="manual", quizmaster_id=ids["ralf"])
    trial = Event(league_id=rover.id, name="Trial", location="Irish Rover", event_date=last_week - timedelta(days=14),
                  source="manual", external_id="trial:rover:abc")
    foreign = Event(league_id=other.id, name="Other quiz", location="Elsewhere", event_date=last_week,
                    source="manual", quizmaster_id=ids["olga"])
    planned = Event(league_id=rover.id, name="Next quiz", location="Irish Rover",
                    event_date=datetime.combine(date.today() + timedelta(days=7), time(20, 0)),
                    source="manual", status=STATUS_PLANNED)
    db.add_all([played, draft, trial, foreign, planned])
    db.flush()
    replace_results(db, played, rover, [ResultRow("Quizzly Bears", 50), ResultRow("Neil's Nerds", 40)])
    replace_results(db, draft, rover, [ResultRow("Secret Team", 60)])
    draft.status = STATUS_DRAFT
    replace_results(db, trial, rover, [ResultRow("Trial Team", 10)])
    trial.status = STATUS_DRAFT  # the setup wizard keeps trial nights as drafts
    replace_results(db, foreign, other, [ResultRow("Foreigners", 30)])
    db.commit()
    ids.update({"rover": rover.id, "other": other.id, "played": played.id, "draft": draft.id, "trial": trial.id,
                "foreign": foreign.id, "planned": planned.id})
    db.close()
    return ids


def make_key(factory, user_id, league_id, scopes=("read",), **kwargs):
    db = factory()
    created = api_keys.create_key(db, db.get(User, user_id), db.get(League, league_id), "test", scopes, **kwargs)
    db.commit()
    raw, key_id = created.raw, created.row.id
    db.close()
    return raw, key_id


def auth(raw):
    return {"Authorization": f"Bearer {raw}"}


# --------------------------------------------------------------------------- #
# Anonymous reads
# --------------------------------------------------------------------------- #

def test_anonymous_reads_public_league_data(client, data):
    leagues = client.get("/api/v1/leagues")
    assert leagues.status_code == 200
    assert {league["slug"] for league in leagues.json()["leagues"]} == {"irish-rover", "other"}
    assert leagues.headers["access-control-allow-origin"] == "*"
    assert leagues.headers["x-ratelimit-limit"] == str(api_v1.ANON_PER_MINUTE)

    league = client.get("/api/v1/leagues/irish-rover").json()
    assert league["name"] == "Irish Rover Quiz League"
    assert league["venues"] == ["Irish Rover"]

    standings = client.get("/api/v1/leagues/irish-rover/standings?timeframe=all").json()
    scoring = [team["name"] for team in standings["teams"] if team["league_points"]]
    assert scoring == ["Quizzly Bears", "Neil's Nerds"]  # drafts and trial nights don't count
    assert "Foreigners" not in [team["name"] for team in standings["teams"]]


def test_nights_hide_drafts_trials_and_other_leagues(client, data):
    past = client.get("/api/v1/leagues/irish-rover/nights?when=past").json()["nights"]
    assert [night["id"] for night in past] == [data["played"]]
    assert past[0]["winners"] == ["Quizzly Bears"]
    upcoming = client.get("/api/v1/leagues/irish-rover/nights").json()["nights"]
    assert [night["id"] for night in upcoming] == [data["planned"]]
    assert upcoming[0]["time"] == "20:00"

    night = client.get(f"/api/v1/leagues/irish-rover/nights/{data['played']}").json()
    assert [row["team"] for row in night["results"]] == ["Quizzly Bears", "Neil's Nerds"]
    assert night["results"][0]["placement"] == 1
    for hidden in ("draft", "trial", "foreign"):
        response = client.get(f"/api/v1/leagues/irish-rover/nights/{data[hidden]}")
        assert response.status_code == 404, hidden
        assert response.json() == {"error": "unknown_night"}


def test_unknown_league_and_bad_parameters(client, data):
    assert client.get("/api/v1/leagues/nope").json() == {"error": "unknown_league"}
    assert client.get("/api/v1/leagues/nope").status_code == 404
    assert client.get("/api/v1/leagues/irish-rover/nights?when=soon").status_code == 422
    assert client.get("/api/v1/leagues/irish-rover/nights?limit=1000").status_code == 422


def test_inactive_league_is_invisible(client, data, factory):
    db = factory()
    db.get(League, data["other"]).is_active = False
    db.commit()
    db.close()
    assert client.get("/api/v1/leagues/other").status_code == 404
    assert [league["slug"] for league in client.get("/api/v1/leagues").json()["leagues"]] == ["irish-rover"]


def test_anonymous_rate_limit(client, data, monkeypatch):
    from app.utils.rate_limit import RateLimiter

    monkeypatch.setattr(api_v1, "anon_limiter", RateLimiter(max_requests=2, window_seconds=60))
    assert client.get("/api/v1/leagues").status_code == 200
    assert client.get("/api/v1/leagues").headers["x-ratelimit-remaining"] == "0"
    limited = client.get("/api/v1/leagues")
    assert limited.status_code == 429
    assert limited.json() == {"error": "rate_limited"}
    assert int(limited.headers["retry-after"]) >= 1


# --------------------------------------------------------------------------- #
# Keys
# --------------------------------------------------------------------------- #

def test_key_is_stored_hashed_and_authenticates(client, data, factory):
    raw, key_id = make_key(factory, data["ralf"], data["rover"])
    assert re.fullmatch(r"ll_[0-9a-f]{8}_[A-Za-z0-9_-]{40,}", raw)
    db = factory()
    row = db.get(ApiKey, key_id)
    assert raw not in (row.key_hash, row.prefix) and row.key_hash == api_keys.hash_key(raw)
    db.close()
    me = client.get("/api/v1/me", headers=auth(raw))
    assert me.status_code == 200
    assert me.json()["league"]["slug"] == "irish-rover"
    assert me.json()["key"]["scopes"] == ["read"]
    assert me.headers["cache-control"] == "private, no-store"
    assert me.headers["x-ratelimit-limit"] == str(api_v1.KEY_PER_MINUTE)
    db = factory()
    assert db.get(ApiKey, key_id).last_used_at is not None
    db.close()


@pytest.mark.parametrize("header", ["Bearer ll_deadbeef_nope", "Bearer garbage", "Basic abc", "Bearer "])
def test_bad_keys_are_401(client, data, header):
    response = client.get("/api/v1/leagues", headers={"Authorization": header})
    assert response.status_code == 401
    assert response.json() == {"error": "invalid_key"}
    assert response.headers["www-authenticate"].startswith("Bearer")


def test_wrong_secret_with_valid_prefix_is_401(client, data, factory):
    raw, _ = make_key(factory, data["ralf"], data["rover"])
    forged = raw[:-4] + ("AAAA" if not raw.endswith("AAAA") else "BBBB")
    assert client.get("/api/v1/me", headers=auth(forged)).status_code == 401


def test_me_needs_a_key(client, data):
    assert client.get("/api/v1/me").json() == {"error": "key_required"}


def test_revoked_expired_and_orphaned_keys_stop_working(client, data, factory):
    revoked, revoked_id = make_key(factory, data["ralf"], data["rover"])
    expired, expired_id = make_key(factory, data["ralf"], data["rover"], expires_in_days=1)
    orphan, _ = make_key(factory, data["vera"], data["rover"])
    for raw in (revoked, expired, orphan):
        assert client.get("/api/v1/me", headers=auth(raw)).status_code == 200
    db = factory()
    api_keys.revoke_key(db.get(ApiKey, revoked_id))
    db.get(ApiKey, expired_id).expires_at = datetime.utcnow() - timedelta(seconds=1)
    db.query(LeagueQuizmaster).filter(LeagueQuizmaster.user_id == data["vera"]).delete()  # role taken away
    db.commit()
    db.close()
    for raw in (revoked, expired, orphan):
        assert client.get("/api/v1/me", headers=auth(raw)).status_code == 401


def test_deactivated_creator_kills_key(client, data, factory):
    raw, _ = make_key(factory, data["ralf"], data["rover"])
    db = factory()
    db.get(User, data["ralf"]).is_active = False
    db.commit()
    db.close()
    assert client.get("/api/v1/me", headers=auth(raw)).status_code == 401


def test_key_never_speaks_for_another_league(client, data, factory):
    raw, _ = make_key(factory, data["ralf"], data["rover"], scopes=("read", "nights:write", "cards:write"))
    for url in ("/api/v1/leagues/other", "/api/v1/leagues/other/standings", "/api/v1/leagues/other/nights",
                f"/api/v1/leagues/other/nights/{data['foreign']}"):
        response = client.get(url, headers=auth(raw))
        assert response.status_code == 403, url
        assert response.json() == {"error": "key_league_mismatch"}
    response = client.post("/api/v1/leagues/other/nights", headers=auth(raw),
                           json={"date": (date.today() + timedelta(days=3)).isoformat(), "name": "X", "venue": "Y"})
    assert response.status_code == 403
    # A night id of the other league under the key's own slug is simply unknown.
    response = client.post(f"/api/v1/leagues/irish-rover/nights/{data['foreign']}/winner-cards", headers=auth(raw))
    assert response.status_code == 404


def test_only_people_with_a_role_can_create_keys(factory, data):
    db = factory()
    with pytest.raises(api_keys.ApiKeyError, match="not_allowed"):
        api_keys.create_key(db, db.get(User, data["guest"]), db.get(League, data["rover"]), "x", ["read"])
    with pytest.raises(api_keys.ApiKeyError, match="not_allowed"):
        api_keys.create_key(db, db.get(User, data["olga"]), db.get(League, data["rover"]), "x", ["read"])
    created = api_keys.create_key(db, db.get(User, data["admin"]), db.get(League, data["other"]), "x",
                                  ["read", "bogus", "cards:write"])
    assert created.row.scopes == ["read", "cards:write"]
    db.close()


def test_active_key_limit_per_user_and_league(factory, data):
    db = factory()
    user, league = db.get(User, data["ralf"]), db.get(League, data["rover"])
    for i in range(api_keys.MAX_ACTIVE_KEYS_PER_USER_AND_LEAGUE):
        api_keys.create_key(db, user, league, f"k{i}", ["read"])
    with pytest.raises(api_keys.ApiKeyError, match="too_many"):
        api_keys.create_key(db, user, league, "one more", ["read"])
    db.close()


# --------------------------------------------------------------------------- #
# Writes
# --------------------------------------------------------------------------- #

def _night_payload(days=10, **extra):
    return {"date": (date.today() + timedelta(days=days)).isoformat(), "time": "19:30", "name": "Pub Quiz",
            "venue": "Irish Rover", **extra}


def test_plan_a_night_with_scope(client, data, factory):
    raw, _ = make_key(factory, data["ralf"], data["rover"], scopes=("read", "nights:write"))
    response = client.post("/api/v1/leagues/irish-rover/nights", headers=auth(raw), json=_night_payload())
    assert response.status_code == 201, response.text
    night = response.json()
    assert night["status"] == "planned" and night["time"] == "19:30" and night["venue"] == "Irish Rover"
    again = client.post("/api/v1/leagues/irish-rover/nights", headers=auth(raw), json=_night_payload())
    assert again.status_code == 409
    assert again.json()["error"] == "night_exists" and again.json()["night"]["id"] == night["id"]
    db = factory()
    entry = db.query(AdminAudit).filter(AdminAudit.target_model == "events").one()
    assert entry.user_id == data["ralf"] and entry.changes["api_key"][1]
    assert db.get(Event, night["id"]).status == STATUS_PLANNED
    db.close()
    listed = client.get("/api/v1/leagues/irish-rover/nights").json()["nights"]
    assert night["id"] in [n["id"] for n in listed]


def test_write_needs_key_scope_and_rights(client, data, factory):
    payload = _night_payload()
    assert client.post("/api/v1/leagues/irish-rover/nights", json=payload).json() == {"error": "key_required"}
    read_only, _ = make_key(factory, data["ralf"], data["rover"])
    response = client.post("/api/v1/leagues/irish-rover/nights", headers=auth(read_only), json=payload)
    assert response.status_code == 403 and response.json() == {"error": "missing_scope"}
    # Vera is quizmaster for the venue "Irish Rover" only.
    vera, _ = make_key(factory, data["vera"], data["rover"], scopes=("read", "nights:write"))
    elsewhere = client.post("/api/v1/leagues/irish-rover/nights", headers=auth(vera),
                            json=_night_payload(venue="Some Other Bar"))
    assert elsewhere.status_code == 403 and elsewhere.json() == {"error": "not_allowed"}
    assert client.post("/api/v1/leagues/irish-rover/nights", headers=auth(vera), json=payload).status_code == 201


def test_night_validation(client, data, factory):
    raw, _ = make_key(factory, data["ralf"], data["rover"], scopes=("read", "nights:write"))
    past = client.post("/api/v1/leagues/irish-rover/nights", headers=auth(raw), json=_night_payload(days=-1))
    assert past.status_code == 400 and past.json() == {"error": "in_past"}
    far = client.post("/api/v1/leagues/irish-rover/nights", headers=auth(raw), json=_night_payload(days=4000))
    assert far.json() == {"error": "too_long"}
    bad = client.post("/api/v1/leagues/irish-rover/nights", headers=auth(raw), json={"date": "tomorrow"})
    assert bad.status_code == 422


def test_winner_cards_via_api(client, data, factory):
    raw, _ = make_key(factory, data["ralf"], data["rover"], scopes=("read", "cards:write"))
    url = f"/api/v1/leagues/irish-rover/nights/{data['played']}/winner-cards"
    assert client.get(url + ".pdf", headers=auth(raw)).json() == {"error": "no_cards"}
    response = client.post(url, headers=auth(raw))
    assert response.status_code == 200, response.text
    cards = response.json()["cards"]
    assert sorted(card["prize"] for card in cards) == ["estimate", "first", "second", "third"]
    assert all(card["redeem_url"].endswith(card["code"]) for card in cards)
    again = client.post(url, headers=auth(raw)).json()["cards"]
    assert sorted(c["code"] for c in again) == sorted(c["code"] for c in cards)  # idempotent
    db = factory()
    assert db.query(QRCode).filter(QRCode.event_id == data["played"]).count() == 4
    db.close()
    pdf = client.get(response.json()["pdf_url"].replace("http://testserver", ""), headers=auth(raw))
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")


def test_winner_cards_need_scope_and_no_trial_nights(client, data, factory):
    read_only, _ = make_key(factory, data["ralf"], data["rover"])
    url = f"/api/v1/leagues/irish-rover/nights/{data['played']}/winner-cards"
    assert client.post(url, headers=auth(read_only)).json() == {"error": "missing_scope"}
    raw, _ = make_key(factory, data["ralf"], data["rover"], scopes=("read", "cards:write"))
    trial = client.post(f"/api/v1/leagues/irish-rover/nights/{data['trial']}/winner-cards", headers=auth(raw))
    assert trial.status_code == 403


def test_bad_key_attempts_are_rate_limited(client, data, monkeypatch):
    from app.utils.rate_limit import RateLimiter

    monkeypatch.setattr(api_v1, "bad_key_limiter", RateLimiter(max_requests=2, window_seconds=60))
    headers = {"Authorization": "Bearer ll_deadbeef_guess"}
    assert [client.get("/api/v1/leagues", headers=headers).status_code for _ in range(3)] == [401, 401, 429]


# --------------------------------------------------------------------------- #
# Key management page
# --------------------------------------------------------------------------- #

def _csrf(html):
    return re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)


def test_quizmaster_creates_and_revokes_a_key(client, data, factory):
    login(client, data["ralf"])
    page = client.get(f"/quizmaster/api-keys?league_id={data['rover']}")
    assert page.status_code == 200
    token = _csrf(page.text)
    created = client.post("/quizmaster/api-keys", headers={"Origin": ORIGIN},
                          data={"csrf_token": token, "league_id": data["rover"], "name": "Website",
                                "scopes": ["nights:write"], "expires": "90"})
    assert created.status_code == 200
    assert created.headers["cache-control"] == "no-store"
    raw = re.search(r'value="(ll_[0-9a-f]{8}_[^"]+)"', created.text).group(1)
    me = client.get("/api/v1/me", headers=auth(raw)).json()
    assert me["key"]["scopes"] == ["read", "nights:write"] and me["key"]["expires_at"]
    db = factory()
    key = db.query(ApiKey).one()
    assert db.query(AdminAudit).filter(AdminAudit.target_model == "api_keys").count() == 1
    assert "key_hash" not in json.dumps(db.query(AdminAudit).first().changes) or \
        db.query(AdminAudit).first().changes["key_hash"][1] == "***"
    key_id = key.id
    db.close()
    revoke = client.post(f"/quizmaster/api-keys/{key_id}/revoke", headers={"Origin": ORIGIN},
                         data={"csrf_token": token})
    assert revoke.status_code == 303
    client.cookies.clear()
    assert client.get("/api/v1/me", headers=auth(raw)).status_code == 401


def test_key_page_refuses_foreign_league_and_bad_token(client, data, factory):
    login(client, data["ralf"])
    token = _csrf(client.get("/quizmaster/api-keys").text)
    foreign = client.post("/quizmaster/api-keys", headers={"Origin": ORIGIN},
                          data={"csrf_token": token, "league_id": data["other"], "name": "x"})
    assert foreign.status_code == 403
    forged = client.post("/quizmaster/api-keys", headers={"Origin": ORIGIN},
                         data={"csrf_token": "forged", "league_id": data["rover"], "name": "x"})
    assert forged.status_code == 403
    db = factory()
    assert db.query(ApiKey).count() == 0
    db.close()


def test_others_cannot_see_or_revoke_my_key(client, data, factory):
    raw, key_id = make_key(factory, data["ralf"], data["rover"])
    login(client, data["vera"])
    page = client.get(f"/quizmaster/api-keys?league_id={data['rover']}")
    assert "ll_" + raw.split("_")[1] not in page.text
    token = _csrf(page.text)
    client.post(f"/quizmaster/api-keys/{key_id}/revoke", headers={"Origin": ORIGIN}, data={"csrf_token": token})
    db = factory()
    assert db.get(ApiKey, key_id).revoked_at is None
    db.close()
    login(client, data["admin"])
    admin_page = client.get(f"/quizmaster/api-keys?league_id={data['rover']}")
    assert raw.split("_")[1] in admin_page.text


def test_guest_without_role_is_sent_away(client, data):
    login(client, data["guest"])
    assert client.get("/quizmaster/api-keys").status_code == 303


def test_rate_limiter_hit_reports_remaining_and_prunes(monkeypatch):
    from app.utils import rate_limit

    limiter = rate_limit.RateLimiter(max_requests=2, window_seconds=60)
    assert limiter.hit("a") == (True, 1, 0)
    assert limiter.hit("a") == (True, 0, 0)
    allowed, remaining, retry = limiter.hit("a")
    assert (allowed, remaining) == (False, 0) and 1 <= retry <= 60
    monkeypatch.setattr(rate_limit, "PRUNE_THRESHOLD", 2)
    clock = [1000.0]
    monkeypatch.setattr(rate_limit.time, "monotonic", lambda: clock[0])
    limiter = rate_limit.RateLimiter(max_requests=5, window_seconds=10)
    for name in ("x", "y", "z"):
        limiter.hit(name)
    clock[0] += 11
    limiter.hit("fresh")
    assert set(limiter._hits) == {"fresh"}
