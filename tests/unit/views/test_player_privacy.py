#!/usr/bin/env python3
"""Player privacy (#215): short public names, display names, hide switch,
data export and name removal on account deletion."""
import base64
import json
import re
from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient
from itsdangerous import TimestampSigner
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.auth.middleware as auth_middleware
import app.db as app_db
from app import main
from app.db_migrations import add_user_display_name_column
from app.models import Base, Event, EventPlayer, League, Team, TeamMembership, User
from app.player_privacy import export_user_data, validate_display_name
from app.players import player_standings, public_player_name, record_user_attendance
from app.quiz_results import STATUS_DRAFT, ResultRow, replace_results
from app.templates_config import templates
from app.views import leaderboard as leaderboard_view
from app.views import public as public_view

ORIGIN = "http://testserver"


@pytest.fixture()
def factory(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    for module in (app_db, auth_middleware, leaderboard_view, public_view):
        monkeypatch.setattr(module, "SessionLocal", session_factory)
    monkeypatch.setitem(templates.env.globals, "is_quizmaster", lambda user_id: False)

    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    for dep in (app_db.get_db, leaderboard_view.get_db, public_view.get_db):
        main.app.dependency_overrides[dep] = override_get_db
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
def quiz(factory):
    """One night: Anna (account, checked in) and typed names in two teams."""
    db = factory()
    league = League(name="Rover", slug="rover", is_active=True)
    anna = User(username="anna", email="anna@example.com", first_name="Anna", last_name="Schmidt",
                is_active=True, is_verified=True)
    other = User(username="bob", email="bob-secret@example.com", is_active=True)
    db.add_all([league, anna, other])
    db.commit()
    event = Event(league_id=league.id, name="Quiz", location="Irish Rover",
                  event_date=datetime.combine(date.today(), datetime.min.time()), source="manual")
    db.add(event)
    db.flush()
    replace_results(db, event, league, [
        ResultRow("Quizzly Bears", 50, players=["anna", "Anna Schmidt", "Padraic O'Brien"]),
        ResultRow("Nerds", 40, players=["Maria del Carmen Lopez", "bob"]),
    ])
    team = db.query(Team).filter_by(name="Quizzly Bears").one()
    db.add(TeamMembership(user_id=anna.id, team_id=team.id, is_captain=True))
    db.add(TeamMembership(user_id=other.id, team_id=team.id))
    db.commit()
    ids = {"league": league.id, "event": event.id, "anna": anna.id, "bob": other.id, "team": team.id}
    db.close()
    return ids


# --- helpers ------------------------------------------------------------------------

@pytest.mark.parametrize("typed, shown", [
    ("Anna Maria Müller", "Anna M."),
    ("anna müller", "anna M."),
    ("Padraic", "Padraic"),
    ("  Anna   M. ", "Anna M."),
    ("Ben -", "Ben"),
    ("", ""),
])
def test_public_player_name(typed, shown):
    assert public_player_name(typed) == shown


@pytest.mark.parametrize("value, ok", [
    ("", True), ("   ", True), ("Anna M.", True), ("Zoë O'Neil-Smith", True), ("Ä", False),
    ("x" * 41, False), ("<script>", False), ("deleted_user_7", False), ("Anna\u0000", False),
])
def test_validate_display_name(value, ok):
    clean, error = validate_display_name(value)
    assert (error is None) is ok
    if ok and value.strip():
        assert clean == " ".join(value.split())


def test_migration_adds_display_name_column_idempotently():
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY, username VARCHAR(50))"))
    with engine.connect() as conn:
        add_user_display_name_column(conn, bind=engine)
        add_user_display_name_column(conn, bind=engine)
    assert "display_name" in [c["name"] for c in inspect(engine).get_columns("users")]


# --- public names ---------------------------------------------------------------------

def test_typed_names_are_shortened_everywhere_public(client, factory, quiz):
    db = factory()
    names = sorted(p["name"] for p in player_standings(db, quiz["league"]))
    full = sorted(p["name"] for p in player_standings(db, quiz["league"], full_names=True))
    db.close()
    assert names == ["Anna S.", "Maria L.", "Padraic O.", "anna", "bob"]
    assert "Padraic O'Brien" in full and "Maria del Carmen Lopez" in full

    pages = [
        client.get(f"/leaderboard/?league_id={quiz['league']}&view=players").text,
        client.get("/embed/leagues/rover?view=players").text,
        json.dumps(client.get("/api/public/leagues/rover/standings").json()),
    ]
    for page in pages:
        assert "Lopez" not in page and "Brien" not in page and "Schmidt" not in page
        assert "Maria L." in page


def test_display_name_and_hide_switch(client, factory, quiz):
    login(client, quiz["anna"])
    profile = client.get("/auth/profile")
    assert profile.status_code == 200 and "Dein Name in Tabellen" in profile.text

    bad = client.post("/auth/update-display-name", data={"display_name": "<b>x</b>"}, headers={"Origin": ORIGIN})
    assert bad.status_code == 400
    saved = client.post("/auth/update-display-name", data={"display_name": "  Quiz   Queen "},
                        headers={"Origin": ORIGIN})
    assert saved.status_code == 303
    players = client.get("/api/public/leagues/rover/standings").json()["players"]
    assert "Quiz Queen" in [p["name"] for p in players]
    assert "anna" not in [p["name"] for p in players]

    hide = client.post("/auth/player-table-visibility", data={"visible": "0"}, headers={"Origin": ORIGIN})
    assert hide.status_code == 303
    players = client.get("/api/public/leagues/rover/standings").json()["players"]
    assert "Quiz Queen" not in [p["name"] for p in players]
    db = factory()
    settings = db.get(User, quiz["anna"]).get_privacy_settings()
    assert settings["points"] == "private" and settings["email"] == "private"
    db.close()

    client.post("/auth/player-table-visibility", data={"visible": "1"}, headers={"Origin": ORIGIN})
    players = client.get("/api/public/leagues/rover/standings").json()["players"]
    assert "Quiz Queen" in [p["name"] for p in players]

    cleared = client.post("/auth/update-display-name", data={"display_name": ""}, headers={"Origin": ORIGIN})
    assert cleared.status_code == 303
    assert "anna" in [p["name"] for p in client.get("/api/public/leagues/rover/standings").json()["players"]]


def test_profile_routes_need_login_and_same_origin(client, quiz):
    assert client.get("/auth/export-data").status_code == 303
    assert client.post("/auth/update-display-name", data={"display_name": "X Y"},
                       headers={"Origin": ORIGIN}).headers["location"] == "/auth/login"
    login(client, quiz["anna"])
    forged = client.post("/auth/player-table-visibility", data={"visible": "0"},
                         headers={"Origin": "https://evil.example"})
    assert forged.status_code == 403


def test_checkin_takes_over_typed_real_name_of_own_team_only(factory, quiz):
    db = factory()
    event = db.get(Event, quiz["event"])
    nerds = db.query(Team).filter_by(name="Nerds").one()
    padraic = User(username="paddy", email="p@example.com", first_name="Padraic", last_name="O'Brien",
                   is_active=True)
    db.add(padraic)
    db.flush()
    # Padraic was typed for Quizzly Bears; checking in with another team must not grab the row.
    record_user_attendance(db, event, padraic, nerds.id, "checkin")
    typed = db.query(EventPlayer).filter_by(event_id=event.id, name="Padraic O'Brien").one()
    assert typed.user_id is None
    # With the same team the typed row becomes the user's own.
    db.query(EventPlayer).filter_by(event_id=event.id, user_id=padraic.id).delete()
    record_user_attendance(db, event, padraic, quiz["team"], "checkin")
    assert typed.user_id == padraic.id
    db.close()


def test_checkin_never_takes_over_a_row_by_display_name(factory, quiz):
    db = factory()
    event = db.get(Event, quiz["event"])
    carla = User(username="carla", email="c@example.com", chosen_display_name="Padraic O'Brien", is_active=True)
    db.add(carla)
    db.flush()
    own = record_user_attendance(db, event, carla, quiz["team"], "checkin")
    typed = db.query(EventPlayer).filter_by(event_id=event.id, name="Padraic O'Brien").one()
    assert typed.user_id is None and own.id != typed.id
    db.close()


@pytest.mark.parametrize("value", [
    "Deleted User", "deleted.user", "DELETED-USER 7", "Deleted  User", "Gelöschter Nutzer",
])
def test_display_name_rejects_deleted_user_spellings(value):
    assert validate_display_name(value)[1] is not None


@pytest.mark.parametrize("value, ok", [
    ("Jörg Weiß", True), ("Łukasz Żółć", True), ("José Núñez", True), ("Anna 2", True),
    ("\u0410nna", False),   # Cyrillic A
    ("Ann\u03bf", False),   # Greek omicron
    ("Anna\uff11", False),  # full-width digit
    ("Anna_B", False), ("李小龙", False),
])
def test_display_name_latin_script_only(value, ok):
    assert (validate_display_name(value)[1] is None) is ok


def test_display_name_cannot_impersonate_other_users(client, factory, quiz):
    db = factory()
    db.add(User(username="carla", email="c@example.com", chosen_display_name="Quiz Queen", is_active=True))
    db.commit()
    anna = db.get(User, quiz["anna"])
    for taken in ("bob", "BOB", "Quiz Queen", "quiz  queen", "QuizQueen", "Car La"):
        assert validate_display_name(taken, db=db, user=anna)[1] is not None, taken
    # Her own username is fine, as is a free name.
    assert validate_display_name("Anna", db=db, user=anna) == ("Anna", None)
    assert validate_display_name("Anna S.", db=db, user=anna) == ("Anna S.", None)
    db.close()

    login(client, quiz["anna"])
    response = client.post("/auth/update-display-name", data={"display_name": "Bob"}, headers={"Origin": ORIGIN})
    assert response.status_code == 400
    db = factory()
    assert db.get(User, quiz["anna"]).chosen_display_name is None
    db.close()


def test_public_profile_shows_display_name_not_username(client, factory, quiz):
    db = factory()
    anna = db.get(User, quiz["anna"])
    anna.username = "anna_secret_login"
    db.commit()
    db.close()
    page = client.get(f"/auth/user/{quiz['anna']}").text
    assert "anna_secret_login" in page

    db = factory()
    db.get(User, quiz["anna"]).chosen_display_name = "Quiz Queen"
    db.commit()
    db.close()
    page = client.get(f"/auth/user/{quiz['anna']}").text
    assert "Quiz Queen" in page and "anna_secret_login" not in page


def test_admin_can_save_a_user_with_display_name(client, factory, quiz, monkeypatch):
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
    boss = User(username="boss", email="boss@example.com", is_active=True, is_admin=True)
    db.add(boss)
    db.get(User, quiz["anna"]).chosen_display_name = "Quiz Queen"
    db.commit()
    boss_id = boss.id
    db.close()
    login(client, boss_id)

    form = client.get(f"/admin/user/{quiz['anna']}")
    assert form.status_code == 200
    assert 'name="chosen_display_name"' in form.text and 'value="Quiz Queen"' in form.text
    assert 'name="display_name"' not in form.text

    token = re.search(r'name="csrf_token" value="([^"]+)"', form.text).group(1)
    saved = client.post(f"/admin/user/{quiz['anna']}", headers={"Origin": ORIGIN}, data={
        "csrf_token": token, "username": "anna", "email": "anna@example.com", "chosen_display_name": "Anna Banana",
    })
    assert saved.status_code == 303
    db = factory()
    assert db.get(User, quiz["anna"]).chosen_display_name == "Anna Banana"
    db.close()
    assert client.get("/admin/user").status_code == 200


# --- export ---------------------------------------------------------------------------

def test_data_export(client, factory, quiz):
    db = factory()
    draft = Event(league_id=quiz["league"], name="Draft", location="Irish Rover",
                  event_date=datetime.combine(date.today(), datetime.min.time()).replace(hour=20),
                  source="manual", status=STATUS_DRAFT)
    db.add(draft)
    db.flush()
    replace_results(db, draft, db.get(League, quiz["league"]), [ResultRow("Quizzly Bears", 99, players=["anna"])])
    db.commit()
    db.close()

    login(client, quiz["anna"])
    response = client.get("/auth/export-data")
    assert response.status_code == 200
    assert "attachment" in response.headers["content-disposition"]
    assert response.headers["cache-control"] == "no-store"
    data = response.json()
    assert data["account"]["email"] == "anna@example.com"
    assert data["team_memberships"][0]["team"] == "Quizzly Bears"
    published = [n for n in data["quiz_nights_played"] if n["status"] != STATUS_DRAFT]
    assert published[0]["team_placement"] == 1 and published[0]["team_quiz_points"] == 50
    assert [r["quiz_points"] for r in data["team_results"]] == [50]  # the draft stays out
    assert "points" in data["privacy_settings"]
    # Never other people's e-mail addresses (Bob is in the same team).
    assert "bob-secret@example.com" not in response.text


def test_export_contains_only_own_data(factory, quiz):
    db = factory()
    data = export_user_data(db, db.get(User, quiz["bob"]))
    db.close()
    assert data["account"]["username"] == "bob"
    assert "anna@example.com" not in json.dumps(data)


# --- deletion ---------------------------------------------------------------------------

def test_deleting_account_removes_name_from_all_nights(client, factory, quiz):
    login(client, quiz["anna"])
    assert client.post("/auth/delete-account", headers={"Origin": ORIGIN}).status_code == 200
    db = factory()
    rows = db.query(EventPlayer).filter_by(event_id=quiz["event"]).all()
    names = {row.name for row in rows}
    assert "anna" not in names and "Anna Schmidt" not in names
    anonymised = [row for row in rows if row.user_id == quiz["anna"]]
    assert len(anonymised) == 2  # her own row and the typed duplicate "Anna Schmidt"
    assert all(row.name_key.startswith("#deleted:") for row in anonymised)
    assert db.get(User, quiz["anna"]).chosen_display_name is None
    # Team results stay intact
    standings = player_standings(db, quiz["league"])
    assert "Padraic O." in [p["name"] for p in standings]
    league = db.get(League, quiz["league"])
    event = db.get(Event, quiz["event"])
    # A re-sent roster must not publish the typed name again.
    replace_results(db, event, league, [
        ResultRow("Quizzly Bears", 50, players=["Anna Schmidt", "Padraic O'Brien"]),
        ResultRow("Nerds", 40, players=["Maria del Carmen Lopez", "bob"]),
    ])
    db.commit()
    assert "Anna S." not in [p["name"] for p in player_standings(db, quiz["league"])]
    db.close()


def test_deleting_account_spares_namesake_at_another_table(client, factory, quiz):
    db = factory()
    nerds = db.query(Team).filter_by(name="Nerds").one().id
    # The typed "Anna Schmidt" played for the Nerds, not with Anna's team: another person.
    namesake = db.query(EventPlayer).filter_by(event_id=quiz["event"], name="Anna Schmidt").one()
    namesake.team_id = nerds
    db.commit()
    namesake_id = namesake.id
    db.close()

    login(client, quiz["anna"])
    assert client.post("/auth/delete-account", headers={"Origin": ORIGIN}).status_code == 200
    db = factory()
    row = db.get(EventPlayer, namesake_id)
    assert row.name == "Anna Schmidt" and row.user_id is None and row.name_key == "anna schmidt"
    assert db.query(EventPlayer).filter_by(user_id=quiz["anna"]).count() == 1
    db.close()
