"""Bilingual LeagueLedger: browser default, explicit choice, per-user preference, mail language."""
import base64
import json
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from itsdangerous import TimestampSigner
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.auth.middleware as auth_middleware
import app.db as app_db
from app import language, main
from app.i18n import mail_language, parse_accept_language
from app.models import Base, Event, EventResult, League, Team, TeamMembership, User
from app.security import get_password_hash
from app.templates_config import templates
from app.views import auth as auth_view
from app.views import leaderboard as leaderboard_view
from app.views import leagues as leagues_view
from app.views.teams import actions as team_actions
from app.views.teams import routes as team_routes

ORIGIN = "http://testserver"


# --------------------------------------------------------------------------- #
# Accept-Language
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("header,expected", [
    ("de-DE,de;q=0.9,en;q=0.8", "de"),
    ("en-GB,en;q=0.9,de;q=0.8", "en"),
    ("en;q=0.3, de;q=0.8", "de"),              # q-values, not order, decide
    ("fr-FR,fr;q=0.9,de;q=0.5,en;q=0.4", "de"),  # best *supported* language
    ("fr-FR,fr;q=0.9", "en"),                   # neither German nor English: English
    ("pl, es;q=0.5", "en"),
    ("de;q=0, fr", "en"),                       # q=0 means "not acceptable"
    ("*", "de"),
    ("*, de;q=0", "en"),
    ("EN-us", "en"),
    ("de;q=abc, en;q=0.5", "en"),               # broken q-value counts as 0
    ("en;q=2, de;q=0.5", "de"),                 # out-of-range q-value counts as 0
])
def test_accept_language_picks_best_supported_language(header, expected):
    assert parse_accept_language(header) == expected


@pytest.mark.parametrize("header", [None, "", "   ", ",,;"])
def test_no_usable_accept_language_leaves_the_default_to_the_caller(header):
    assert parse_accept_language(header) is None


def test_mail_language_prefers_the_recipient():
    request = SimpleNamespace(query_params={"lang": "en"}, session={}, headers={}, scope={})
    assert mail_language(SimpleNamespace(language="de"), request) == "de"
    assert mail_language(SimpleNamespace(language=None), request) == "en"
    assert mail_language(SimpleNamespace(language="xx"), None) == "de"
    assert mail_language(None, None) == "de"


# --------------------------------------------------------------------------- #
# App-level fixtures (main.app, in-memory SQLite)
# --------------------------------------------------------------------------- #

@pytest.fixture()
def db_factory(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    for module in (app_db, auth_middleware, language, leagues_view, team_routes):
        monkeypatch.setattr(module, "SessionLocal", factory)
    monkeypatch.setitem(templates.env.globals, "is_quizmaster", lambda user_id: False)

    def override_get_db():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    for dep in (app_db.get_db, team_routes.get_db, leagues_view.get_db, leaderboard_view.get_db):
        main.app.dependency_overrides[dep] = override_get_db
    for limiter in (auth_view.login_ip_limiter, auth_view.login_account_limiter, auth_view.mail_limiter):
        limiter.reset()
    yield factory
    main.app.dependency_overrides.clear()
    engine.dispose()


@pytest.fixture()
def client(db_factory):
    # No context manager: skip the startup hook that would dial MySQL.
    return TestClient(main.app, follow_redirects=False)


def add_user(factory, username="anna", language=None, **extra):
    db = factory()
    user = User(username=username, email=f"{username}@example.com", hashed_password=get_password_hash("Secret-pass-1"),
                is_active=True, is_verified=True, language=language, **extra)
    db.add(user)
    db.commit()
    user_id = user.id
    db.close()
    return user_id


def stored_language(factory, user_id):
    db = factory()
    try:
        return db.get(User, user_id).language
    finally:
        db.close()


def forge_session(client, **data):
    payload = base64.b64encode(json.dumps(data).encode())
    client.cookies.set("session", TimestampSigner(main.SECRET_KEY).sign(payload).decode())


def page_lang(response):
    return response.text.split('<html lang="', 1)[1].split('"', 1)[0]


# --------------------------------------------------------------------------- #
# Default from the browser, explicit choice wins
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("header,expected", [
    ("fr-FR,fr;q=0.9", "en"),
    ("en-US,en;q=0.9", "en"),
    ("fr, de;q=0.5", "de"),
])
def test_page_language_follows_the_browser(client, header, expected):
    assert page_lang(client.get("/about", headers={"Accept-Language": header})) == expected


def test_page_without_accept_language_is_german(client):
    assert page_lang(client.get("/about")) == "de"


def test_session_choice_beats_the_browser(client):
    client.get("/about?lang=de")
    assert page_lang(client.get("/about", headers={"Accept-Language": "en"})) == "de"


def test_lang_on_an_image_or_feed_does_not_switch_the_ui(client):
    client.get("/leaderboard/nights/999/share-square.png?lang=en")
    assert page_lang(client.get("/about", headers={"Accept-Language": "de"})) == "de"


def test_user_preference_beats_the_browser_but_not_the_session(client, db_factory):
    user_id = add_user(db_factory, language="en")
    forge_session(client, user_id=user_id)
    assert page_lang(client.get("/about", headers={"Accept-Language": "de"})) == "en"
    forge_session(client, user_id=user_id, language="de")
    assert page_lang(client.get("/about", headers={"Accept-Language": "de"})) == "de"


def test_switching_language_persists_for_a_logged_in_user(client, db_factory):
    user_id = add_user(db_factory, language="de")
    forge_session(client, user_id=user_id)
    assert page_lang(client.get("/about?lang=en")) == "en"
    assert stored_language(db_factory, user_id) == "en"
    client.get("/about?lang=fr")  # unsupported: ignored
    assert stored_language(db_factory, user_id) == "en"


def test_switching_language_anonymously_touches_no_account(client, db_factory):
    user_id = add_user(db_factory)
    client.get("/about?lang=en")
    assert stored_language(db_factory, user_id) is None


# --------------------------------------------------------------------------- #
# Login, logout, profile
# --------------------------------------------------------------------------- #

def login(client, username="anna", headers=None):
    return client.post("/auth/login", data={"username": username, "password": "Secret-pass-1"},
                       headers={"Origin": ORIGIN, **(headers or {})})


def test_login_makes_the_stored_preference_the_session_language(client, db_factory):
    add_user(db_factory, language="en")
    client.get("/about?lang=de")
    assert login(client).status_code == 303
    assert page_lang(client.get("/about", headers={"Accept-Language": "de"})) == "en"


def test_login_stores_the_current_ui_language_if_none_is_set(client, db_factory):
    user_id = add_user(db_factory)
    client.get("/about?lang=en")
    assert login(client).status_code == 303
    assert stored_language(db_factory, user_id) == "en"
    assert page_lang(client.get("/about")) == "en"


def test_login_adopts_the_browser_language_without_explicit_choice(client, db_factory):
    user_id = add_user(db_factory)
    assert login(client, headers={"Accept-Language": "es-ES,es;q=0.9"}).status_code == 303
    assert stored_language(db_factory, user_id) == "en"


def test_logout_keeps_the_page_language(client, db_factory):
    add_user(db_factory, language="en")
    login(client)
    client.get("/auth/logout")
    assert page_lang(client.get("/about", headers={"Accept-Language": "de"})) == "en"


def test_registration_stores_the_ui_language(client, db_factory, monkeypatch):
    sent = []

    async def fake_send(**kwargs):
        sent.append(kwargs)

    monkeypatch.setattr("app.utils.mail.send_verification_email", fake_send)
    client.get("/about?lang=en")
    response = client.post("/auth/register", headers={"Origin": ORIGIN}, data={
        "username": "ben", "email": "ben@example.com", "password": "Secret!pass1", "confirm_password": "Secret!pass1"})
    assert response.status_code == 200
    db = db_factory()
    assert db.query(User).filter_by(username="ben").one().language == "en"
    db.close()
    assert sent[0]["lang"] == "en"


def test_profile_language_select(client, db_factory):
    user_id = add_user(db_factory, language="de")
    forge_session(client, user_id=user_id)
    profile = client.get("/auth/profile")
    assert 'name="language"' in profile.text and 'action="/auth/save-profile"' in profile.text
    saved = client.post("/auth/save-profile", data={"language": "de", "display_name": ""}, headers={"Origin": ORIGIN})
    assert saved.status_code == 303 and "/auth/profile?message=" in saved.headers["location"]
    assert stored_language(db_factory, user_id) == "de"
    response = client.post("/auth/update-language", data={"language": "en"}, headers={"Origin": ORIGIN})
    assert response.status_code == 303
    assert "Language+saved." in response.headers["location"]
    assert stored_language(db_factory, user_id) == "en"
    assert page_lang(client.get("/about", headers={"Accept-Language": "de"})) == "en"
    client.post("/auth/update-language", data={"language": "klingon"}, headers={"Origin": ORIGIN})
    assert stored_language(db_factory, user_id) == "en"


def test_profile_language_requires_login(client, db_factory):
    response = client.post("/auth/update-language", data={"language": "en"}, headers={"Origin": ORIGIN})
    assert response.status_code == 303
    assert response.headers["location"] == "/auth/login"


# --------------------------------------------------------------------------- #
# Mails in the recipient's language
# --------------------------------------------------------------------------- #

def test_join_request_mail_goes_to_the_captain_in_the_captains_language(client, db_factory, monkeypatch):
    captain_id = add_user(db_factory, "captain", language="en")
    german_captain_id = add_user(db_factory, "kapitaen", language="de")
    unset_captain_id = add_user(db_factory, "nobody")
    requester_id = add_user(db_factory, "requester", language="de")
    db = db_factory()
    league = League(name="Rover", slug="rover")
    db.add(league)
    db.commit()
    team = Team(name="Quizzards", league_id=league.id, is_open=False, is_active=True)
    db.add(team)
    db.commit()
    for uid in (captain_id, german_captain_id, unset_captain_id):
        db.add(TeamMembership(user_id=uid, team_id=team.id, is_captain=True))
    db.commit()
    team_id = team.id
    db.close()

    sent = {}

    async def fake_notify(**kwargs):
        sent[kwargs["captain_name"]] = kwargs["lang"]

    monkeypatch.setattr(team_actions, "send_team_join_request_notification", fake_notify)
    forge_session(client, user_id=requester_id, language="de")
    response = client.post(f"/teams/{team_id}/join", data={"message": "Hallo"},
                           headers={"Origin": ORIGIN, "Accept-Language": "de"})
    assert response.status_code == 303
    # stored preference wins; without one the requester's language is used
    assert sent == {"captain": "en", "kapitaen": "de", "nobody": "de"}


def test_password_reset_mail_uses_the_stored_preference(client, db_factory, monkeypatch):
    add_user(db_factory, "anna", language="en")
    add_user(db_factory, "bernd")
    sent = {}

    async def fake_send(**kwargs):
        sent[kwargs["username"]] = kwargs["lang"]

    monkeypatch.setattr(auth_view, "send_password_reset_email", fake_send)
    for email in ("anna@example.com", "bernd@example.com"):
        client.post("/auth/forgot-password", data={"email": email},
                    headers={"Origin": ORIGIN, "Accept-Language": "de"})
    assert sent == {"anna": "en", "bernd": "de"}


def test_invitation_mail_language(db_factory):
    from app.models import Invitation
    from app.views.invitations import invitation_language

    add_user(db_factory, "anna", language="en")
    db = db_factory()
    known = Invitation(email="anna@example.com", language="de")
    unknown = Invitation(email="new@example.com", language="en")
    legacy = Invitation(email="old@example.com", language=None)
    assert invitation_language(db, known) == "en"     # the invitee's own preference wins
    assert invitation_language(db, unknown) == "en"   # language picked when inviting
    assert invitation_language(db, legacy) == "de"
    db.close()


# --------------------------------------------------------------------------- #
# Navbar switch, hreflang on shared public pages
# --------------------------------------------------------------------------- #

def test_navbar_has_a_language_switch_keeping_the_url(client):
    page = client.get("/about?foo=1").text
    nav = page.split("<main", 1)[0]
    assert nav.count("data-language-switch") == 2  # desktop + mobile
    assert 'href="http://testserver/about?foo=1&amp;lang=en"' in nav
    assert 'href="http://testserver/about?foo=1&amp;lang=de"' in nav
    assert '>DE</a>' in nav and '>EN</a>' in nav


def test_league_and_night_pages_have_hreflang_alternates(client, db_factory):
    db = db_factory()
    league = League(name="Rover", slug="rover", is_active=True)
    db.add(league)
    db.commit()
    team = Team(name="Quizzards", league_id=league.id)
    event = Event(name="Quiz", league_id=league.id, event_date=datetime.combine(date.today() - timedelta(days=1),
                                                                                datetime.min.time()))
    db.add_all([team, event])
    db.commit()
    db.add(EventResult(event_id=event.id, team_id=team.id, points=42))
    db.commit()
    event_id = event.id
    db.close()

    league_page = client.get("/leagues/rover", headers={"Accept-Language": "en"})
    assert league_page.status_code == 200
    assert '<link rel="alternate" hreflang="de" href="http://testserver/leagues/rover?lang=de">' in league_page.text
    assert '<link rel="alternate" hreflang="en" href="http://testserver/leagues/rover?lang=en">' in league_page.text
    assert "share-square.png?lang=en" in league_page.text

    night = client.get(f"/leaderboard/nights/{event_id}")
    assert night.status_code == 200
    url = f"http://testserver/leaderboard/nights/{event_id}"
    assert f'<link rel="alternate" hreflang="en" href="{url}?lang=en">' in night.text
    assert f'<link rel="alternate" hreflang="x-default" href="{url}">' in night.text
