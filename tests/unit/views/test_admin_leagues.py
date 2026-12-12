#!/usr/bin/env python3
"""Tests for the league admin UI (app/views/admin_leagues.py)."""
import re
from datetime import datetime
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

from app.auth import middleware as auth_middleware
from app.auth.middleware import SessionAuthBackend
from app.db import get_db
from app.models import Base, Event, League, Team, User
from app.views import admin_leagues

APP_DIR = Path(__file__).resolve().parents[3] / "app"


@pytest.fixture()
def session_factory(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    # The auth backend opens its own session; point it at the test database.
    monkeypatch.setattr(auth_middleware, "SessionLocal", factory)
    return factory


@pytest.fixture()
def db(session_factory):
    session = session_factory()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture()
def users(db):
    admin = User(username="admin", email="admin@example.com", hashed_password="x", is_admin=True)
    player = User(username="player", email="player@example.com", hashed_password="x", is_admin=False)
    default = League(name="Default League", slug="default", is_active=True)
    db.add_all([admin, player, default])
    db.commit()
    return {"admin": admin.id, "player": player.id, "default_league": default.id}


@pytest.fixture()
def client(session_factory, users):
    app = FastAPI()
    app.add_middleware(AuthenticationMiddleware, backend=SessionAuthBackend())
    app.add_middleware(SessionMiddleware, secret_key="test-secret")
    app.mount("/static", StaticFiles(directory=str(APP_DIR / "static")), name="static")
    app.include_router(admin_leagues.router, prefix="/admin/leagues")

    @app.get("/_test/login/{user_id}")
    async def _login(request: Request, user_id: int):
        request.session["user_id"] = user_id
        return {"ok": True}

    def _get_db():
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = _get_db
    return TestClient(app)


def login(client, user_id):
    assert client.get(f"/_test/login/{user_id}").status_code == 200


def csrf_from(client, url="/admin/leagues"):
    response = client.get(url)
    assert response.status_code == 200
    match = re.search(r'name="csrf_token" value="([^"]+)"', response.text)
    assert match, "form must carry a CSRF token"
    return match.group(1)


def as_admin(client, users):
    login(client, users["admin"])
    return csrf_from(client, "/admin/leagues/new")


def get_league(session_factory, **filters):
    session = session_factory()
    try:
        return session.query(League).filter_by(**filters).first()
    finally:
        session.close()


# --- Permissions ----------------------------------------------------------------

@pytest.mark.parametrize(
    "method,url",
    [
        ("get", "/admin/leagues"),
        ("get", "/admin/leagues/new"),
        ("post", "/admin/leagues/new"),
        ("get", "/admin/leagues/1"),
        ("post", "/admin/leagues/1"),
        ("post", "/admin/leagues/1/archive"),
        ("post", "/admin/leagues/1/restore"),
        ("post", "/admin/leagues/1/delete"),
    ],
)
def test_non_admin_is_denied(client, users, method, url):
    login(client, users["player"])
    response = getattr(client, method)(url)
    assert response.status_code == 403


def test_anonymous_is_denied(client):
    # Anonymous visitors need to log in (401); logged-in non-admins get 403.
    assert client.get("/admin/leagues").status_code == 401
    assert client.post("/admin/leagues/new", data={"name": "Sneaky"}).status_code in (401, 403)


def test_non_admin_cannot_create_even_with_token(client, users, session_factory):
    token = as_admin(client, users)
    login(client, users["player"])
    response = client.post("/admin/leagues/new", data={"name": "Sneaky", "csrf_token": token})
    assert response.status_code == 403
    assert get_league(session_factory, name="Sneaky") is None


def test_state_changes_are_post_only(client, users):
    login(client, users["admin"])
    for url in ("/admin/leagues/1/archive", "/admin/leagues/1/restore", "/admin/leagues/1/delete"):
        assert client.get(url).status_code == 405


# --- CSRF -----------------------------------------------------------------------

def test_post_without_csrf_token_is_rejected(client, users, session_factory):
    login(client, users["admin"])
    response = client.post("/admin/leagues/new", data={"name": "No Token League"})
    assert response.status_code == 403
    assert get_league(session_factory, name="No Token League") is None


def test_post_with_wrong_csrf_token_is_rejected(client, users, session_factory):
    as_admin(client, users)
    response = client.post(
        f"/admin/leagues/{users['default_league']}/archive", data={"csrf_token": "forged"}
    )
    assert response.status_code == 403


# --- Create ---------------------------------------------------------------------

def test_list_shows_leagues(client, users):
    login(client, users["admin"])
    response = client.get("/admin/leagues")
    assert response.status_code == 200
    assert "Default League" in response.text


def test_create_league_derives_slug(client, users, session_factory):
    token = as_admin(client, users)
    response = client.post(
        "/admin/leagues/new",
        data={
            "name": "  Irish Rover Thursday  ",
            "slug": "",
            "publisher_name": "Irish Rover",
            "description": "Weekly pub quiz",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/admin/leagues"

    league = get_league(session_factory, slug="irish-rover-thursday")
    assert league is not None
    assert league.name == "Irish Rover Thursday"
    assert league.publisher_name == "Irish Rover"
    assert league.is_active is True

    listing = client.get("/admin/leagues")
    assert "Irish Rover Thursday" in listing.text
    assert "created" in listing.text


def test_create_league_with_explicit_slug(client, users, session_factory):
    token = as_admin(client, users)
    client.post("/admin/leagues/new", data={"name": "Rover Cup", "slug": "Rover-Cup-2026", "csrf_token": token})
    assert get_league(session_factory, slug="rover-cup-2026").name == "Rover Cup"


# --- Validation -----------------------------------------------------------------

@pytest.mark.parametrize(
    "data,expected",
    [
        ({"name": ""}, "at least 2 characters"),
        ({"name": "x"}, "at least 2 characters"),
        ({"name": "x" * 101}, "at most 100 characters"),
        ({"name": "default league"}, "name already exists"),
        ({"name": "Another", "slug": "default"}, "slug already exists"),
        ({"name": "Bad Slug", "slug": "bad slug!"}, "Slug may only contain"),
        ({"name": "Bad Slug", "slug": "-leading"}, "Slug may only contain"),
        ({"name": "Long Slug", "slug": "a" * 121}, "at most 120 characters"),
        ({"name": "Long Pub", "publisher_name": "p" * 101}, "at most 100 characters"),
        ({"name": "Long Desc", "description": "d" * 2001}, "at most 2000 characters"),
    ],
)
def test_create_validation(client, users, session_factory, data, expected):
    token = as_admin(client, users)
    response = client.post("/admin/leagues/new", data={**data, "csrf_token": token})
    assert response.status_code == 400
    assert expected in response.text
    session = session_factory()
    try:
        assert session.query(League).count() == 1
    finally:
        session.close()


def test_validation_error_keeps_input(client, users):
    token = as_admin(client, users)
    response = client.post(
        "/admin/leagues/new",
        data={"name": "<b>Rover</b>", "slug": "bad slug", "csrf_token": token},
    )
    assert response.status_code == 400
    # Input is echoed back escaped, not as markup.
    assert "&lt;b&gt;Rover&lt;/b&gt;" in response.text
    assert "<b>Rover</b>" not in response.text


# --- Edit -----------------------------------------------------------------------

def test_edit_league(client, users, session_factory):
    token = as_admin(client, users)
    client.post("/admin/leagues/new", data={"name": "Rover Cup", "csrf_token": token})
    league = get_league(session_factory, slug="rover-cup")

    form = client.get(f"/admin/leagues/{league.id}")
    assert form.status_code == 200
    assert 'value="Rover Cup"' in form.text

    response = client.post(
        f"/admin/leagues/{league.id}",
        data={"name": "Rover Championship", "slug": "rover-champ", "description": "Updated", "csrf_token": token},
        follow_redirects=False,
    )
    assert response.status_code == 303
    updated = get_league(session_factory, id=league.id)
    assert updated.name == "Rover Championship"
    assert updated.slug == "rover-champ"
    assert updated.description == "Updated"


def test_edit_keeping_own_name_and_slug_is_valid(client, users, session_factory):
    token = as_admin(client, users)
    client.post("/admin/leagues/new", data={"name": "Rover Cup", "csrf_token": token})
    league = get_league(session_factory, slug="rover-cup")
    response = client.post(
        f"/admin/leagues/{league.id}",
        data={"name": "Rover Cup", "slug": "rover-cup", "publisher_name": "Rover", "csrf_token": token},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert get_league(session_factory, id=league.id).publisher_name == "Rover"


def test_edit_rejects_duplicate_of_other_league(client, users, session_factory):
    token = as_admin(client, users)
    client.post("/admin/leagues/new", data={"name": "Rover Cup", "csrf_token": token})
    league = get_league(session_factory, slug="rover-cup")
    response = client.post(
        f"/admin/leagues/{league.id}",
        data={"name": "Rover Cup", "slug": "default", "csrf_token": token},
    )
    assert response.status_code == 400
    assert "slug already exists" in response.text
    assert get_league(session_factory, id=league.id).slug == "rover-cup"


def test_default_league_slug_is_locked(client, users, session_factory):
    token = as_admin(client, users)
    response = client.post(
        f"/admin/leagues/{users['default_league']}",
        data={"name": "Rover Default", "slug": "rover", "csrf_token": token},
    )
    assert response.status_code == 400
    assert "cannot be changed" in response.text
    # Renaming without touching the slug is fine.
    response = client.post(
        f"/admin/leagues/{users['default_league']}",
        data={"name": "Rover Default", "slug": "default", "csrf_token": token},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert get_league(session_factory, slug="default").name == "Rover Default"


def test_edit_unknown_league_is_404(client, users):
    token = as_admin(client, users)
    assert client.get("/admin/leagues/9999").status_code == 404
    assert client.post("/admin/leagues/9999", data={"name": "Ghost", "csrf_token": token}).status_code == 404


# --- Archive / restore / delete ---------------------------------------------------

def _league_with_event(session_factory):
    session = session_factory()
    try:
        league = League(name="Rover League", slug="rover", is_active=True)
        session.add(league)
        session.commit()
        session.add_all([
            Event(name="Quiz Night", league_id=league.id, event_date=datetime(2026, 11, 26)),
            Team(name="Quizzly Bears", league_id=league.id),
        ])
        session.commit()
        return league.id
    finally:
        session.close()


def test_archive_and_restore_league(client, users, session_factory):
    league_id = _league_with_event(session_factory)
    token = as_admin(client, users)

    response = client.post(f"/admin/leagues/{league_id}/archive", data={"csrf_token": token}, follow_redirects=False)
    assert response.status_code == 303
    assert get_league(session_factory, id=league_id).is_active is False

    archived = client.get("/admin/leagues?show=archived")
    assert "Rover League" in archived.text
    assert "Rover League" not in client.get("/admin/leagues?show=active").text

    client.post(f"/admin/leagues/{league_id}/restore", data={"csrf_token": token})
    assert get_league(session_factory, id=league_id).is_active is True


def test_archive_keeps_league_data(client, users, session_factory):
    league_id = _league_with_event(session_factory)
    token = as_admin(client, users)
    client.post(f"/admin/leagues/{league_id}/archive", data={"csrf_token": token})
    session = session_factory()
    try:
        assert session.query(Event).filter_by(league_id=league_id).count() == 1
        assert session.query(Team).filter_by(league_id=league_id).count() == 1
    finally:
        session.close()


def test_delete_league_in_use_is_blocked(client, users, session_factory):
    league_id = _league_with_event(session_factory)
    token = as_admin(client, users)
    response = client.post(f"/admin/leagues/{league_id}/delete", data={"csrf_token": token})
    assert response.status_code == 200  # redirected back to the list
    assert "cannot be deleted" in response.text
    assert "Archive it instead" in response.text
    assert get_league(session_factory, id=league_id) is not None


def test_delete_empty_league(client, users, session_factory):
    token = as_admin(client, users)
    client.post("/admin/leagues/new", data={"name": "Typo Leauge", "csrf_token": token})
    league = get_league(session_factory, slug="typo-leauge")
    response = client.post(f"/admin/leagues/{league.id}/delete", data={"csrf_token": token}, follow_redirects=False)
    assert response.status_code == 303
    assert get_league(session_factory, id=league.id) is None


def test_delete_league_removes_its_share_image_look(client, users, session_factory):
    from app.models import VenueBrand
    token = as_admin(client, users)
    client.post("/admin/leagues/new", data={"name": "Branded", "csrf_token": token})
    league = get_league(session_factory, slug="branded")
    db = session_factory()
    db.add(VenueBrand(league_id=league.id, venue="Irish Rover", background_color="#123c30"))
    db.commit()
    db.close()
    response = client.post(f"/admin/leagues/{league.id}/delete", data={"csrf_token": token}, follow_redirects=False)
    assert response.status_code == 303
    assert get_league(session_factory, id=league.id) is None
    db = session_factory()
    assert db.query(VenueBrand).count() == 0
    db.close()


def test_default_league_cannot_be_archived_or_deleted(client, users, session_factory):
    token = as_admin(client, users)
    default_id = users["default_league"]
    response = client.post(f"/admin/leagues/{default_id}/archive", data={"csrf_token": token})
    assert "cannot be archived" in response.text
    response = client.post(f"/admin/leagues/{default_id}/delete", data={"csrf_token": token})
    assert "cannot be deleted" in response.text
    league = get_league(session_factory, id=default_id)
    assert league is not None and league.is_active is True


def test_list_counts_are_per_league(client, users, session_factory):
    league_id = _league_with_event(session_factory)
    login(client, users["admin"])
    response = client.get("/admin/leagues")
    rows = response.text.split("<tr")
    rover_row = next(row for row in rows if f'/admin/leagues/{league_id}"' in row)
    default_row = next(row for row in rows if f'/admin/leagues/{users["default_league"]}"' in row)
    def cells(row):
        return re.findall(r'<td class="p-3 text-center">(\d+)</td>', row)
    assert cells(rover_row) == ["1", "1", "0"]
    assert cells(default_row) == ["0", "0", "0"]


# --- Wiring in the real app -------------------------------------------------------

def test_main_app_routes_leagues_before_generic_admin():
    """/admin/leagues must reach this router, not the generic /admin/{model_name}.

    Anonymous requests get a clean 401 from ``admin_leagues``; the generic admin
    route would fail differently (its ``require_admin`` redirect target is not a
    route name). No startup event runs because the client is not used as a
    context manager, so no database is needed.
    """
    from app.main import app

    client = TestClient(app, raise_server_exceptions=False)
    for url in ("/admin/leagues", "/admin/leagues/new", "/admin/leagues/1"):
        response = client.get(url)
        assert response.status_code == 401, url


# --- Seasons ----------------------------------------------------------------------

def test_admin_manages_seasons(client, users, session_factory):
    from app.models import Season

    token = as_admin(client, users)
    league_id = users["default_league"]
    response = client.post(
        f"/admin/leagues/{league_id}/seasons",
        data={"name": "Rover League 2027", "start_date": "2027-01-01", "end_date": "2027-12-31", "csrf_token": token},
        follow_redirects=False,
    )
    assert response.status_code == 303
    page = client.get(f"/admin/leagues/{league_id}")
    assert "Rover League 2027" in page.text
    assert "halfway standings until 30.06.2027" in page.text  # flash
    assert "/embed/leagues/default" in page.text  # embed snippet

    session = session_factory()
    season = session.query(Season).filter_by(league_id=league_id).one()
    assert season.halfway_date is None
    session.close()

    client.post(
        f"/admin/leagues/{league_id}/seasons/{season.id}",
        data={"name": "Rover League 2027", "start_date": "2027-01-01", "end_date": "2027-12-31",
              "halfway_date": "2027-06-24", "csrf_token": token},
        follow_redirects=False,
    )
    session = session_factory()
    assert str(session.get(Season, season.id).halfway_date) == "2027-06-24"
    session.close()

    bad = client.post(
        f"/admin/leagues/{league_id}/seasons",
        data={"name": "Broken", "start_date": "2027-05-01", "end_date": "2027-01-01", "csrf_token": token},
        follow_redirects=False,
    )
    assert bad.status_code == 303
    assert "cannot end before it starts" in client.get(f"/admin/leagues/{league_id}").text

    client.post(f"/admin/leagues/{league_id}/seasons/{season.id}/delete", data={"csrf_token": token},
                follow_redirects=False)
    session = session_factory()
    assert session.query(Season).count() == 0
    session.close()


def test_season_routes_need_admin_and_csrf(client, users):
    login(client, users["player"])
    assert client.post(f"/admin/leagues/{users['default_league']}/seasons",
                       data={"name": "X", "start_date": "2027-01-01", "end_date": "2027-12-31"},
                       follow_redirects=False).status_code in (302, 303, 401, 403)
    token = as_admin(client, users)
    assert token
    assert client.post(f"/admin/leagues/{users['default_league']}/seasons",
                       data={"name": "X", "start_date": "2027-01-01", "end_date": "2027-12-31",
                             "csrf_token": "wrong"}).status_code == 403


# --- Scoring rules: points per place, tie rule, warning + log (#222) ------------

from app.models import EventResult, LeagueChange, Season  # noqa: E402


@pytest.mark.parametrize(
    "text,expected,error",
    [
        ("", None, None),
        ("10, 8, 6, 5, 4, 3, 2, 1", [10, 8, 6, 5, 4, 3, 2, 1], None),
        ("12;10 8  8,0", [12, 10, 8, 8, 0], None),
        ("5", [5], None),
        ("10, 8.5, 6", None, "not_int"),
        ("10, abc", None, "not_int"),
        ("10, -1", None, "negative"),
        ("8, 10", None, "increasing"),
        (", ".join(["1"] * 51), None, "too_many"),
    ],
)
def test_parse_points_scheme(text, expected, error):
    assert admin_leagues.parse_points_scheme(text) == (expected, error)


def test_parse_points_scheme_accepts_an_unchanged_decimal_table():
    """A table set elsewhere with decimals must not block saving other fields."""
    assert admin_leagues.parse_points_scheme("10, 7.5, 5", current=[10, 7.5, 5]) == ([10, 7.5, 5], None)
    assert admin_leagues.parse_points_scheme("10, 7.5, 4", current=[10, 7.5, 5]) == (None, "not_int")


def _post_edit(client, league_id, token, **extra):
    data = {"name": "Rover League", "slug": "rover", "csrf_token": token}
    data.update(extra)
    return client.post(f"/admin/leagues/{league_id}", data=data, follow_redirects=False)


def _published_night(session_factory, league_id, when=None, status="published"):
    session = session_factory()
    try:
        event = Event(name="Quiz Night", league_id=league_id, event_date=when or datetime.now(), status=status)
        team = session.query(Team).filter_by(league_id=league_id).first()
        session.add(event)
        session.commit()
        session.add(EventResult(event_id=event.id, team_id=team.id, points=42))
        session.commit()
    finally:
        session.close()


def _changes(session_factory, league_id):
    session = session_factory()
    try:
        return [(c.field, c.old_value, c.new_value, c.affected_nights, c.user_id)
                for c in session.query(LeagueChange).filter_by(league_id=league_id).order_by(LeagueChange.id)]
    finally:
        session.close()


def test_form_shows_scheme_field_preview_and_tie_rule(client, users, session_factory):
    league_id = _league_with_event(session_factory)
    token = as_admin(client, users)
    page = client.get(f"/admin/leagues/{league_id}")
    assert 'name="placement_points" value="10, 8, 6, 5, 4, 3, 2, 1"' in page.text
    assert "data-points-preview" in page.text
    assert 'name="qr_points_tiebreaker" value="1"' in page.text
    assert "js/league-scoring.js" in page.text
    # The event of _league_with_event has no results: nothing to warn about.
    assert "data-scoring-warning" not in page.text
    assert token


def test_create_league_with_scheme_and_tie_rule(client, users, session_factory):
    token = as_admin(client, users)
    response = client.post(
        "/admin/leagues/new",
        data={"name": "Pub Cup", "placement_points": "5, 3, 1", "qr_points_tiebreaker": "1", "csrf_token": token},
        follow_redirects=False,
    )
    assert response.status_code == 303
    league = get_league(session_factory, slug="pub-cup")
    assert league.placement_points == [5, 3, 1]
    assert league.qr_points_tiebreaker is True


def test_create_league_with_default_scheme_stores_null(client, users, session_factory):
    token = as_admin(client, users)
    client.post("/admin/leagues/new",
                data={"name": "Pub Cup", "placement_points": "10, 8, 6, 5, 4, 3, 2, 1", "csrf_token": token})
    league = get_league(session_factory, slug="pub-cup")
    assert league.placement_points is None
    assert league.qr_points_tiebreaker is False


@pytest.mark.parametrize(
    "text,message",
    [
        ("8, 10", "Ein hinterer Platz darf nicht mehr Punkte bekommen als der Platz davor."),
        ("10, -2", "Punkte dürfen nicht negativ sein."),
        ("ten, eight", "Bitte gib ganze Zahlen durch Kommas getrennt ein"),
        (", ".join(["1"] * 51), "Bitte höchstens 50 Einträge."),
    ],
)
def test_invalid_scheme_is_rejected_with_message(client, users, session_factory, text, message):
    league_id = _league_with_event(session_factory)
    token = as_admin(client, users)
    response = _post_edit(client, league_id, token, placement_points=text)
    assert response.status_code == 400
    error = re.search(r'id="placement_points-error">(.*?)</p>', response.text, re.S)
    assert error and message in error.group(1)
    assert get_league(session_factory, id=league_id).placement_points is None
    assert _changes(session_factory, league_id) == []


def test_scheme_change_without_published_nights_needs_no_confirm(client, users, session_factory):
    league_id = _league_with_event(session_factory)
    token = as_admin(client, users)
    response = _post_edit(client, league_id, token, placement_points="12, 9, 7")
    assert response.status_code == 303
    assert get_league(session_factory, id=league_id).placement_points == [12, 9, 7]
    # Still logged, with no nights affected.
    assert _changes(session_factory, league_id) == [
        ("placement_points", "[10, 8, 6, 5, 4, 3, 2, 1]", "[12, 9, 7]", 0, users["admin"]),
    ]


def test_scheme_change_with_published_nights_needs_confirm(client, users, session_factory):
    league_id = _league_with_event(session_factory)
    _published_night(session_factory, league_id)
    token = as_admin(client, users)

    page = client.get(f"/admin/leagues/{league_id}")
    assert "data-scoring-warning" in page.text
    assert "Diese Liga hat 1 veröffentlichte Quizabende." in page.text  # German is the default

    response = _post_edit(client, league_id, token, placement_points="12, 9, 7")
    assert response.status_code == 400
    assert 'id="confirm_scoring_change-error"' in response.text
    assert "Bitte setz zur Bestätigung den Haken." in response.text
    assert 'value="12, 9, 7"' in response.text  # input kept
    assert get_league(session_factory, id=league_id).placement_points is None
    assert _changes(session_factory, league_id) == []

    response = _post_edit(client, league_id, token, placement_points="12, 9, 7", confirm_scoring_change="1")
    assert response.status_code == 303
    assert get_league(session_factory, id=league_id).placement_points == [12, 9, 7]
    assert _changes(session_factory, league_id) == [
        ("placement_points", "[10, 8, 6, 5, 4, 3, 2, 1]", "[12, 9, 7]", 1, users["admin"]),
    ]
    page = client.get(f"/admin/leagues/{league_id}")
    assert 'id="scoring-log"' in page.text and "[12, 9, 7]" in page.text


def test_tie_rule_change_with_published_nights_needs_confirm_and_is_logged(client, users, session_factory):
    league_id = _league_with_event(session_factory)
    _published_night(session_factory, league_id)
    token = as_admin(client, users)
    assert _post_edit(client, league_id, token, qr_points_tiebreaker="1").status_code == 400
    assert get_league(session_factory, id=league_id).qr_points_tiebreaker is False
    response = _post_edit(client, league_id, token, qr_points_tiebreaker="1", confirm_scoring_change="1")
    assert response.status_code == 303
    assert get_league(session_factory, id=league_id).qr_points_tiebreaker is True
    assert _changes(session_factory, league_id) == [("qr_points_tiebreaker", "false", "true", 1, users["admin"])]


def test_unchanged_scheme_saves_other_fields_without_confirm(client, users, session_factory):
    league_id = _league_with_event(session_factory)
    _published_night(session_factory, league_id)
    token = as_admin(client, users)
    response = _post_edit(client, league_id, token, placement_points="10,8,6,5,4,3,2,1", description="New text")
    assert response.status_code == 303
    assert get_league(session_factory, id=league_id).description == "New text"
    assert _changes(session_factory, league_id) == []


def test_only_published_nights_of_the_current_season_trigger_the_warning(client, users, session_factory):
    league_id = _league_with_event(session_factory)
    today = datetime.now().date()
    session = session_factory()
    session.add(Season(league_id=league_id, name="This year", start_date=today.replace(month=1, day=1),
                       end_date=today.replace(month=12, day=31)))
    session.commit()
    session.close()
    # A draft does not count.
    _published_night(session_factory, league_id, status="draft")
    token = as_admin(client, users)
    response = _post_edit(client, league_id, token, placement_points="3, 2, 1")
    assert response.status_code == 303
    assert _changes(session_factory, league_id)[0][3] == 0

    # Without published nights this season, earlier seasons count (their points change too).
    _published_night(session_factory, league_id, when=datetime(today.year - 1, 6, 1))
    assert _post_edit(client, league_id, token, placement_points="5, 2, 1").status_code == 400

    _published_night(session_factory, league_id)
    page = client.get(f"/admin/leagues/{league_id}")
    assert "(This year)" in page.text
    assert _post_edit(client, league_id, token, placement_points="4, 2, 1").status_code == 400


def test_scheme_change_needs_admin(client, users, session_factory):
    league_id = _league_with_event(session_factory)
    token = as_admin(client, users)
    login(client, users["player"])
    response = _post_edit(client, league_id, token, placement_points="1", confirm_scoring_change="1")
    assert response.status_code in (302, 303, 401, 403)
    assert get_league(session_factory, id=league_id).placement_points is None
    assert _changes(session_factory, league_id) == []
