#!/usr/bin/env python3
"""HTTP-level checks for seasons, the player table, the public API/embed,
player check-in and the QR claim with team registration."""
import base64
import json
import re
from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from itsdangerous import TimestampSigner
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.auth.middleware as auth_middleware
import app.db as app_db
from app import main
from app.models import (
    Base,
    Event,
    EventPlayer,
    EventResult,
    League,
    LeagueQuizmaster,
    QRCode,
    Season,
    Team,
    TeamMembership,
    User,
)
from app.quiz_results import ResultRow, replace_results
from app.templates_config import templates
from app.views import checkin as checkin_view
from app.views import leaderboard as leaderboard_view
from app.views import public as public_view
from app.views import quizmaster as quizmaster_view
from app.views import redeem as redeem_view

ORIGIN = "http://testserver"


@pytest.fixture()
def factory(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    modules = (app_db, auth_middleware, redeem_view, leaderboard_view, public_view, checkin_view, quizmaster_view)
    for module in modules:
        monkeypatch.setattr(module, "SessionLocal", session_factory)
    monkeypatch.setitem(templates.env.globals, "is_quizmaster", lambda user_id: False)

    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    for dep in (app_db.get_db, redeem_view.get_db, leaderboard_view.get_db, public_view.get_db,
                checkin_view.get_db, quizmaster_view.get_db):
        main.app.dependency_overrides[dep] = override_get_db
    redeem_view.lookup_limiter.reset()
    redeem_view.redeem_limiter.reset()
    checkin_view.checkin_limiter.reset()
    yield session_factory
    main.app.dependency_overrides.clear()
    engine.dispose()


@pytest.fixture()
def client(factory):
    return TestClient(main.app, follow_redirects=False)


ADMIN_CSRF = "admin-csrf-test-token"


def login(client, user_id):
    payload = base64.b64encode(json.dumps({"user_id": user_id, "admin_csrf_token": ADMIN_CSRF}).encode())
    client.cookies.set("session", TimestampSigner(main.SECRET_KEY).sign(payload).decode())


@pytest.fixture()
def rover(factory):
    db = factory()
    league = League(name="Irish Rover Quiz League", slug="irish-rover", is_active=True)
    db.add(league)
    db.commit()
    this_year = date.today().year
    db.add(Season(league_id=league.id, name=f"Rover League {this_year}",
                  start_date=date(this_year, 1, 1), end_date=date(this_year, 12, 31)))
    users = [User(username=name, email=f"{name}@example.com", is_active=True, is_verified=True)
             for name in ("matin", "ralf", "neil")]
    db.add_all(users)
    db.commit()
    today = datetime.combine(date.today(), datetime.min.time())
    event = Event(league_id=league.id, name="Quiz", location="Irish Rover", event_date=today, source="manual")
    db.add(event)
    db.flush()
    replace_results(db, event, league, [
        ResultRow("Quizzly Bears", 50, players=["matin", "Padraic"]),
        ResultRow("Neil's Nerds", 40, players=["neil"]),
    ])
    db.commit()
    ids = {"league": league.id, "event": event.id, **{u.username: u.id for u in users}}
    db.close()
    return ids


def csrf_from(html):
    return re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)


# --- leaderboard ----------------------------------------------------------------

def test_leaderboard_defaults_to_current_season_and_shows_player_table(client, rover):
    page = client.get(f"/leaderboard/?league_id={rover['league']}&view=teams")
    assert page.status_code == 200
    assert f"Rover League {date.today().year}" in page.text
    assert "Quizzly Bears" in page.text
    players = client.get(f"/leaderboard/?league_id={rover['league']}&view=players")
    assert players.status_code == 200
    assert "Padraic" in players.text and "matin" in players.text
    halfway = client.get(f"/leaderboard/?league_id={rover['league']}&stage=halfway")
    assert halfway.status_code == 200


def test_leaderboard_accepts_period_shortcuts(client, rover):
    for value in ("all", "month", "week"):
        assert client.get(f"/leaderboard/?league_id={rover['league']}&season={value}").status_code == 200


# --- public API & embed -----------------------------------------------------------

def test_public_standings_json_is_cors_open(client, rover):
    response = client.get("/api/public/leagues/irish-rover/standings", headers={"Origin": "https://irishrover.de"})
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "*"
    data = response.json()
    assert data["league"]["slug"] == "irish-rover"
    assert data["season"]["name"].startswith("Rover League")
    assert [t["name"] for t in data["teams"]] == ["Quizzly Bears", "Neil's Nerds"]
    assert data["players"][0]["league_points"] == 10
    assert {p["name"] for p in data["players"]} == {"matin", "Padraic", "neil"}
    assert data["is_halfway"] is False
    assert client.get("/api/public/leagues").json()["leagues"][0]["slug"] == "irish-rover"


def test_public_standings_unknown_league(client, rover):
    assert client.get("/api/public/leagues/nope/standings").status_code == 404


def test_embed_can_be_framed_and_printed(client, rover):
    response = client.get("/embed/leagues/irish-rover?view=both&print=1")
    assert response.status_code == 200
    csp = response.headers["content-security-policy"]
    assert "frame-ancestors *" in csp and "x-frame-options" not in response.headers
    assert "Quizzly Bears" in response.text and "Padraic" in response.text
    assert "window.print" in response.text
    # Plain embed has no print script; the halfway view only counts nights up to the halfway date.
    halfway = client.get("/embed/leagues/irish-rover?view=teams&stage=halfway")
    assert "window.print" not in halfway.text
    if date.today() > date(date.today().year, 6, 30):
        assert "Quizzly Bears" not in halfway.text


def test_wordpress_plugin_zip(client, rover):
    response = client.get("/integrations/wordpress/leagueledger.zip")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    assert response.content[:2] == b"PK"


# --- player check-in --------------------------------------------------------------

def checkin_url(league_id, venue="Irish Rover"):
    return f"/checkin/irish-rover?venue={venue.replace(' ', '%20')}&sig={checkin_view.checkin_signature(league_id, venue)}"


def test_checkin_rejects_forged_links(client, rover):
    login(client, rover["ralf"])
    assert client.get("/checkin/irish-rover?venue=Irish%20Rover&sig=deadbeef").status_code == 404
    assert client.get(f"/checkin/irish-rover?venue=Elsewhere&sig={checkin_view.checkin_signature(rover['league'], 'Irish Rover')}").status_code == 404


def test_checkin_sends_anonymous_players_to_login_and_back(client, rover):
    response = client.get(checkin_url(rover["league"]))
    assert response.status_code == 303
    assert response.headers["location"].startswith("/auth/login?next=%2Fcheckin%2Firish-rover")


def test_checkin_claims_team_and_records_player(client, factory, rover):
    login(client, rover["ralf"])
    page = client.get(checkin_url(rover["league"]))
    assert page.status_code == 200
    assert "Neil&#39;s Nerds" in page.text or "Neil's Nerds" in page.text  # unregistered team offered
    db = factory()
    nerds = db.query(Team).filter_by(name="Neil's Nerds").one()
    db.close()
    response = client.post(
        "/checkin/irish-rover",
        data={"csrf_token": csrf_from(page.text), "venue": "Irish Rover",
              "sig": checkin_view.checkin_signature(rover["league"], "Irish Rover"), "team_id": str(nerds.id)},
        headers={"Origin": ORIGIN},
    )
    assert response.status_code == 200, response.text
    db = factory()
    player = db.query(EventPlayer).filter_by(user_id=rover["ralf"]).one()
    assert player.team_id == nerds.id and player.event_id == rover["event"]  # today's night is reused
    assert db.query(TeamMembership).filter_by(user_id=rover["ralf"], team_id=nerds.id).one().is_captain
    db.close()
    players = client.get("/api/public/leagues/irish-rover/standings").json()["players"]
    assert {"ralf", "neil"} <= {p["name"] for p in players}


def test_checkin_can_register_a_new_team(client, factory, rover):
    login(client, rover["matin"])
    page = client.get(checkin_url(rover["league"]))
    response = client.post(
        "/checkin/irish-rover",
        data={"csrf_token": csrf_from(page.text), "venue": "Irish Rover",
              "sig": checkin_view.checkin_signature(rover["league"], "Irish Rover"), "new_team_name": "Late Arrivals"},
        headers={"Origin": ORIGIN},
    )
    assert response.status_code == 200
    db = factory()
    team = db.query(Team).filter_by(name="Late Arrivals").one()
    assert db.query(EventPlayer).filter_by(user_id=rover["matin"]).one().team_id == team.id
    db.close()


def test_checkin_poster_only_for_quizmasters(client, factory, rover):
    login(client, rover["neil"])
    assert client.get(f"/checkin/poster?league_id={rover['league']}&venue=Irish%20Rover").status_code == 303
    db = factory()
    db.add(LeagueQuizmaster(league_id=rover["league"], user_id=rover["neil"], venue="Irish Rover"))
    db.commit()
    db.close()
    poster = client.get(f"/checkin/poster?league_id={rover['league']}&venue=Irish%20Rover")
    assert poster.status_code == 200
    assert "data:image/png;base64," in poster.text


# --- QR claim -----------------------------------------------------------------------

def make_code(factory, league_id, event_id=None, code="WIN-1ST"):
    db = factory()
    db.add(QRCode(code=code, points=3, title="1st Place", league_id=league_id, event_id=event_id))
    db.commit()
    db.close()


def test_redeem_redirects_to_login_with_next(client, factory, rover):
    make_code(factory, rover["league"])
    response = client.get("/redeem/WIN-1ST")
    assert response.status_code == 303
    assert response.headers["location"] == "/auth/login?next=/redeem/WIN-1ST"


def test_login_page_remembers_next_for_later(client, rover):
    client.get("/auth/login?next=/redeem/WIN-1ST")
    # The session cookie now carries login_next for the POST/OAuth callback.
    assert "session" in client.cookies


def test_redeem_lets_a_new_player_register_team_and_records_attendance(client, factory, rover):
    make_code(factory, rover["league"], event_id=rover["event"])
    login(client, rover["neil"])
    page = client.get("/redeem/WIN-1ST")
    assert page.status_code == 200
    assert "new_team_name" in page.text
    response = client.post("/redeem/apply/WIN-1ST", data={"new_team_name": "Best Looking Team"},
                           headers={"Origin": ORIGIN})
    assert response.status_code == 200, response.text
    db = factory()
    team = db.query(Team).filter_by(name="Best Looking Team").one()
    assert db.query(TeamMembership).filter_by(user_id=rover["neil"], team_id=team.id).count() == 1
    assert db.query(EventPlayer).filter_by(user_id=rover["neil"], event_id=rover["event"]).one().team_id == team.id
    db.close()


def test_redeem_refuses_registered_team_of_others(client, factory, rover):
    db = factory()
    owner = User(username="owner", email="o@example.com")
    team = Team(name="Closed Shop", league_id=rover["league"])
    db.add_all([owner, team])
    db.flush()
    db.add(TeamMembership(user_id=owner.id, team_id=team.id, is_captain=True))
    db.commit()
    team_id = team.id
    db.close()
    make_code(factory, rover["league"])
    login(client, rover["matin"])
    response = client.post("/redeem/apply/WIN-1ST", data={"team_id": str(team_id)}, headers={"Origin": ORIGIN})
    assert response.status_code == 400


# --- quizmaster form ------------------------------------------------------------------

def test_quizmaster_form_books_players_and_reuses_checkin_night(client, factory, rover):
    db = factory()
    db.add(LeagueQuizmaster(league_id=rover["league"], user_id=rover["ralf"], venue=None))
    # A check-in opened tomorrow's night already (no results yet).
    tomorrow = date.today() + timedelta(days=1)
    night = Event(league_id=rover["league"], name="Quiz night", location="Irish Rover",
                  event_date=datetime.combine(tomorrow, datetime.min.time()), source="manual")
    db.add(night)
    db.commit()
    night_id = night.id
    db.close()
    login(client, rover["ralf"])
    form = client.get(f"/quizmaster/results/new?league_id={rover['league']}")
    response = client.post("/quizmaster/results/new", data={
        "csrf_token": csrf_from(form.text), "league_id": str(rover["league"]), "venue": "Irish Rover",
        "name": "Rover Quiz", "event_date": tomorrow.isoformat(), "quizmaster_name": "Christian",
        "team_name": ["Quizzly Bears", "Neil's Nerds"], "points": ["30", "45"],
        "players": ["matin", "neil, Padraic"],
    }, headers={"Origin": ORIGIN})
    assert response.status_code == 303, response.text
    assert response.headers["location"] == f"/quizmaster/?saved={night_id}"
    db = factory()
    names = sorted((p.name for p in db.query(EventPlayer).filter_by(event_id=night_id)), key=str.casefold)
    assert names == ["matin", "neil", "Padraic"]
    db.close()
    edit = client.get(f"/quizmaster/events/{night_id}/edit")
    assert "neil, Padraic" in edit.text or "Padraic, neil" in edit.text


def test_print_view_shows_all_rows_by_default(client, rover, monkeypatch):
    from app.views import public

    monkeypatch.setattr(public, "EMBED_DEFAULT_LIMIT", 1)
    framed = client.get("/embed/leagues/irish-rover?view=teams").text
    printed = client.get("/embed/leagues/irish-rover?view=teams&print=1").text
    assert "Quizzly Bears" in framed and "Nerds" not in framed
    assert "Quizzly Bears" in printed and "Nerds" in printed
    capped = client.get("/embed/leagues/irish-rover?view=teams&print=1&limit=1").text
    assert "Nerds" not in capped


def test_wordpress_plugin_uses_safe_fetch_and_host_allowlist():
    from pathlib import Path

    source = Path("integrations/wordpress/leagueledger/leagueledger.php").read_text()
    assert "wp_safe_remote_get(" in source
    assert "wp_remote_get(" not in source.replace("wp_safe_remote_get(", "")
    assert "leagueledger_allowed_hosts" in source


def test_deleting_account_anonymises_player_rows(client, factory, rover):
    login(client, rover["matin"])
    response = client.post("/auth/delete-account", headers={"Origin": ORIGIN})
    assert response.status_code == 200, response.text
    db = factory()
    player = db.query(EventPlayer).filter_by(user_id=rover["matin"]).one()
    assert player.name == f"deleted_user_{rover['matin']}"
    assert "matin" not in player.name_key and player.name_key.startswith("#deleted:")
    db.close()
    players = client.get("/api/public/leagues/irish-rover/standings").json()["players"]
    assert all("matin" not in p["name"] for p in players)
    assert all(not p["name"].startswith("deleted_user_") for p in players)


def test_admin_delete_removes_player_rows(client, factory, rover, monkeypatch):
    from app.views import admin as admin_view

    monkeypatch.setattr(admin_view, "SessionLocal", factory)

    def override():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    main.app.dependency_overrides[admin_view.get_db] = override
    db = factory()
    db.add(User(username="boss", email="boss@example.com", is_active=True, is_admin=True))
    db.commit()
    boss = db.query(User).filter_by(username="boss").one().id
    nerds = db.query(Team).filter_by(name="Neil's Nerds").one().id
    db.close()
    login(client, boss)
    assert client.post(f"/admin/user/{rover['matin']}/delete", data={"csrf_token": ADMIN_CSRF}, headers={"Origin": "http://testserver"}).status_code == 303
    # A team with night results is refused (#299: merge instead); nothing of it is touched
    assert client.post(f"/admin/team/{nerds}/delete", data={"csrf_token": ADMIN_CSRF}, headers={"Origin": "http://testserver"}).status_code == 409
    db = factory()
    assert db.query(EventPlayer).filter_by(team_id=nerds).count() > 0
    db.query(EventResult).filter_by(team_id=nerds).delete()
    db.commit()
    db.close()
    assert client.post(f"/admin/team/{nerds}/delete", data={"csrf_token": ADMIN_CSRF}, headers={"Origin": "http://testserver"}).status_code == 303
    db = factory()
    assert db.query(EventPlayer).filter_by(user_id=rover["matin"]).count() == 0
    assert db.query(EventPlayer).filter_by(team_id=nerds).count() == 0
    assert db.query(EventPlayer).filter_by(name="Padraic").count() == 1
    db.close()


def test_deleting_account_removes_quizmaster_and_publican_roles(client, factory, rover):
    from app.models import VenuePublican

    db = factory()
    db.add(LeagueQuizmaster(league_id=rover["league"], user_id=rover["ralf"], venue="Irish Rover"))
    db.add(VenuePublican(league_id=rover["league"], user_id=rover["ralf"], venue="Irish Rover"))
    db.commit()
    db.close()
    login(client, rover["ralf"])
    assert client.post("/auth/delete-account", headers={"Origin": ORIGIN}).status_code == 200
    db = factory()
    assert db.query(LeagueQuizmaster).filter_by(user_id=rover["ralf"]).count() == 0
    assert db.query(VenuePublican).filter_by(user_id=rover["ralf"]).count() == 0
    db.close()


def test_admin_delete_clears_roles_and_audit_references(client, factory, rover, monkeypatch):
    from app.models import EventChange, EventResult, VenuePublican
    from app.views import admin as admin_view

    monkeypatch.setattr(admin_view, "SessionLocal", factory)

    def override():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    main.app.dependency_overrides[admin_view.get_db] = override
    db = factory()
    db.add(User(username="boss", email="boss@example.com", is_active=True, is_admin=True))
    ralf, neil, event_id = rover["ralf"], rover["neil"], rover["event"]
    db.add(VenuePublican(league_id=rover["league"], user_id=ralf, venue="Irish Rover"))
    db.add(LeagueQuizmaster(league_id=rover["league"], user_id=neil, venue="Irish Rover", created_by=ralf))
    db.add(EventChange(event_id=event_id, user_id=ralf, action="edit", summary="fixed a score"))
    event = db.get(Event, event_id)
    event.quizmaster_id = ralf
    for result in db.query(EventResult).filter_by(event_id=event_id):
        result.entered_by = ralf
    db.commit()
    boss = db.query(User).filter_by(username="boss").one().id
    db.close()
    login(client, boss)
    assert client.post(f"/admin/user/{ralf}/delete", data={"csrf_token": ADMIN_CSRF}, headers={"Origin": "http://testserver"}).status_code == 303
    db = factory()
    assert db.get(User, ralf) is None
    assert db.query(VenuePublican).filter_by(user_id=ralf).count() == 0
    assert db.query(LeagueQuizmaster).filter_by(user_id=neil).one().created_by is None
    change = db.query(EventChange).filter_by(event_id=event_id).one()
    assert change.user_id is None and change.summary == "fixed a score"
    assert db.get(Event, event_id).quizmaster_id is None
    assert all(r.entered_by is None for r in db.query(EventResult).filter_by(event_id=event_id))
    db.close()
