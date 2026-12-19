#!/usr/bin/env python3
"""Second batch of fixes from issue #299 (found during the full docs review)."""
import os
import secrets
import subprocess
import sys
from datetime import datetime, timedelta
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

from app import bookings, calendar_feed
from app.auth import middleware as auth_middleware
from app.auth.middleware import SessionAuthBackend
from app.db import get_db
from app.models import (
    AdminAudit,
    Base,
    Event,
    League,
    Pub,
    PubTable,
    TableBooking,
    Team,
    TeamJoinRequest,
    TeamMembership,
    User,
)
from app.quiz_results import ResultRow, replace_results
from app.templates_config import templates
from app.utils import mail
from app.views import admin, admin_leagues, admin_pubs, dashboard
from app.views import auth as auth_view
from app.views.teams import routes as team_routes

ROOT = Path(__file__).resolve().parents[3]
PASSWORD = "Qm!" + secrets.token_hex(6) + "Z9"  # made up per run, passes the strength rule
APP_DIR = ROOT / "app"


@pytest.fixture()
def session_factory(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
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
def sent(monkeypatch):
    """Mails that reach the SMTP step (nothing is sent)."""
    outbox = []

    def fake_send(msg, recipients):
        outbox.append({"to": list(recipients), "subject": str(msg["Subject"])})
        return True

    monkeypatch.setattr(mail, "_send_smtp_email", fake_send)
    return outbox


@pytest.fixture()
def world(db):
    """A league with one night: Bears won, Nerds second. Anna captains the Bears."""
    league = League(name="Irish Rover", slug="default", is_active=True)
    boss = User(username="boss", email="boss@example.com", hashed_password="x", is_admin=True, is_verified=True)
    anna = User(username="anna", email="anna@example.com", hashed_password="x", is_verified=True)
    carl = User(username="carl", email="carl@example.com", hashed_password="x", is_verified=True)
    db.add_all([league, boss, anna, carl])
    db.commit()
    event = Event(league_id=league.id, name="Quiz", location="Irish Rover",
                  event_date=datetime.now().replace(microsecond=0) - timedelta(days=2), source="manual")
    db.add(event)
    db.flush()
    replace_results(db, event, league, [ResultRow("Quizzly Bears", 50), ResultRow("Nerds", 40)])
    bears = db.query(Team).filter_by(name="Quizzly Bears").one()
    nerds = db.query(Team).filter_by(name="Nerds").one()
    db.add(TeamMembership(user_id=anna.id, team_id=bears.id, is_admin=True, is_captain=True))
    db.commit()
    return {"league": league.id, "event": event.id, "boss": boss.id, "anna": anna.id, "carl": carl.id,
            "bears": bears.id, "nerds": nerds.id}


@pytest.fixture()
def client(session_factory, world, sent, monkeypatch):
    monkeypatch.setitem(templates.env.globals, "is_quizmaster", lambda user_id: False)
    app = FastAPI()
    app.add_middleware(AuthenticationMiddleware, backend=SessionAuthBackend())
    app.add_middleware(SessionMiddleware, secret_key="test-secret")
    app.mount("/static", StaticFiles(directory=str(APP_DIR / "static")), name="static")
    app.include_router(admin_leagues.router, prefix="/admin/leagues")
    app.include_router(admin_pubs.router, prefix="/admin/pubs")
    app.include_router(admin.router, prefix="/admin")
    app.include_router(auth_view.router, prefix="/auth")
    app.include_router(dashboard.router, prefix="/dashboard")
    app.include_router(team_routes.router, prefix="/teams")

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

    for dependency in (get_db, admin.get_db, team_routes.get_db):
        app.dependency_overrides[dependency] = _get_db
    return TestClient(app, follow_redirects=False)


def login(client, user_id):
    client.get(f"/_test/login/{user_id}")


def csrf(client):
    import re

    page = client.get("/admin/leagues/new")
    return re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)


# --- join requests: the answer mail really goes out ---------------------------

@pytest.mark.parametrize("action, status, word", [
    ("approve", "approved", "Approved"),
    ("deny", "denied", "Denied"),
])
def test_answering_a_join_request_mails_the_player(client, db, world, sent, action, status, word):
    db.add(TeamJoinRequest(team_id=world["bears"], user_id=world["carl"], request_token="tok-1"))
    db.commit()
    login(client, world["anna"])

    response = client.get(f"/teams/{action}-request/tok-1", headers={"accept-language": "en"})

    assert response.status_code == 200
    db.expire_all()
    assert db.query(TeamJoinRequest).one().status == status
    is_member = db.query(TeamMembership).filter_by(team_id=world["bears"], user_id=world["carl"]).count() == 1
    assert is_member is (action == "approve")
    assert [entry["to"] for entry in sent] == [["carl@example.com"]]
    assert word in sent[0]["subject"] or "Quizzly Bears" in sent[0]["subject"]


def test_a_stranger_cannot_answer_a_join_request_and_no_mail_goes_out(client, db, world, sent):
    db.add(TeamJoinRequest(team_id=world["bears"], user_id=world["carl"], request_token="tok-2"))
    db.commit()
    login(client, world["carl"])

    client.get("/teams/approve-request/tok-2")

    db.expire_all()
    assert db.query(TeamJoinRequest).one().status == "pending"
    assert sent == []


# --- team names ----------------------------------------------------------------

def test_renaming_a_team_checks_the_name(client, db, world):
    login(client, world["anna"])
    url = f"/teams/{world['bears']}/update"

    taken = client.post(url, data={"team_name": "  nerds "})
    assert taken.status_code == 303
    assert "error=Team+name+already+exists" in taken.headers["location"]
    blank = client.post(url, data={"team_name": "   "})
    assert "error=Please+enter+a+team+name" in blank.headers["location"]
    long_name = client.post(url, data={"team_name": "x" * 101})
    assert "error=Team+names+have+at+most+100+characters" in long_name.headers["location"]
    db.expire_all()
    assert db.get(Team, world["bears"]).name == "Quizzly Bears"

    page = client.get(taken.headers["location"], headers={"accept-language": "en"})
    assert "Team name already exists" in page.text
    # Only the known messages are shown, never free text from the URL.
    forged = client.get(f"/teams/{world['bears']}?error=Call+0900+now")
    assert "Call 0900 now" not in forged.text

    # Its own name in another spelling and a new name are fine; spaces are tidied.
    assert client.post(url, data={"team_name": "QUIZZLY  Bears", "is_open": "on"}).headers["location"] == f"/teams/{world['bears']}"
    db.expire_all()
    team = db.get(Team, world["bears"])
    assert team.name == "QUIZZLY Bears" and team.is_open is True


def test_creating_a_team_checks_the_name_and_the_old_edit_route_is_gone(client, db, world):
    login(client, world["carl"])

    taken = client.post("/teams/create", data={"name": "NERDS", "league_id": world["league"]})
    assert "error=Team+name+already+exists" in taken.headers["location"]
    too_long = client.post("/teams/create", data={"name": "y" * 101, "league_id": world["league"]})
    assert "error=Team+names+have+at+most+100+characters" in too_long.headers["location"]
    assert db.query(Team).count() == 2

    created = client.post("/teams/create", data={"name": " The  Late Shift ", "league_id": world["league"],
                                                 "is_open": "true", "description": "ignored"})
    assert created.status_code == 303 and "error=" not in created.headers["location"]
    team = db.query(Team).filter_by(name="The Late Shift").one()
    assert team.is_open is False and not team.description

    # /teams/{id}/edit had no form and skipped every check.
    login(client, world["anna"])
    assert client.post(f"/teams/{world['bears']}/edit", data={"name": "Nerds"}).status_code in (404, 405)


# --- registration and login ------------------------------------------------------

@pytest.mark.parametrize("username", ["ab", "has space", "me@example.com", "x" * 31, "umlaut-ä"])
def test_registration_refuses_names_the_profile_would_refuse(client, db, username):
    response = client.post("/auth/register", data={
        "username": username, "email": "new@example.com",
        "password": PASSWORD, "confirm_password": PASSWORD,
    }, headers={"accept-language": "en"})

    assert "Usernames have 3 to 30 characters" in response.text
    assert db.query(User).filter_by(email="new@example.com").count() == 0


def test_registration_accepts_a_valid_name(client, db, sent):
    response = client.post("/auth/register", data={
        "username": " quiz_fan-7 ", "email": "fan@example.com",
        "password": PASSWORD, "confirm_password": PASSWORD,
    })

    assert response.status_code == 200
    assert db.query(User).filter_by(username="quiz_fan-7").count() == 1
    assert [entry["to"] for entry in sent] == [["fan@example.com"]]


def test_login_page_offers_no_switch_without_effect(client):
    page = client.get("/auth/login")
    assert page.status_code == 200
    assert 'name="remember"' not in page.text


# --- dashboard ---------------------------------------------------------------------

def test_dashboard_shows_the_players_real_standing(client, db, world):
    login(client, world["anna"])

    page = client.get("/dashboard/", headers={"accept-language": "en"})

    assert page.status_code == 200
    assert "Quizzly Bears" in page.text
    assert ">1.<" in page.text and "/ 2<" in page.text  # place 1 of 2, big on the team card (#326)
    assert f'/leaderboard/nights/{world["event"]}' in page.text
    # The league table is the real one: both teams of the night, nobody invented.
    assert "Nerds" in page.text
    for invented in ("Quiz Masters", "Trivia Titans", "Beer Brainiacs"):
        assert invented not in page.text
    assert "Recent Activity" not in page.text


def test_dashboard_without_a_team_or_results(client, db, world):
    login(client, world["carl"])
    page = client.get("/dashboard/", headers={"accept-language": "en"})
    assert page.status_code == 200
    # #326: no team yet = three guided steps with one main button.
    assert "Three steps and you are in the league" in page.text and 'href="/teams/"' in page.text
    assert "Quizzly Bears" in page.text  # the league's table, read-only

    # A league without any result shows no table at all.
    db.query(Event).delete()
    db.commit()
    empty = client.get("/dashboard/", headers={"accept-language": "en"})
    assert empty.status_code == 200
    assert "League table" not in empty.text

    client.cookies.clear()
    assert client.get("/dashboard/").status_code == 303


# --- mail -------------------------------------------------------------------------

def test_smtp_connections_have_a_timeout(monkeypatch):
    seen = {}

    class FakeSMTP:
        def __init__(self, host, port, timeout=None):
            seen["timeout"] = timeout

        def starttls(self):
            raise OSError("server went silent")

        def close(self):
            seen["closed"] = True

    monkeypatch.setattr(mail.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(mail, "MAIL_SSL_TLS", False)
    monkeypatch.setattr(mail, "MAIL_STARTTLS", True)

    assert mail._send_smtp_email(object(), ["a@example.com"]) is False
    assert seen == {"timeout": mail.MAIL_TIMEOUT, "closed": True}
    assert mail.MAIL_TIMEOUT > 0

    monkeypatch.setenv("MAIL_TIMEOUT", "7.5")
    assert mail._mail_timeout() == 7.5
    for bad in ("0", "-3", "soon"):
        monkeypatch.setenv("MAIL_TIMEOUT", bad)
        assert mail._mail_timeout() == 20.0


# --- admin --------------------------------------------------------------------------

def test_subscription_changes_are_audited(client, db, world):
    pub = Pub(name="The Harp", slug="the-harp", is_active=True)
    db.add(pub)
    db.commit()
    login(client, world["boss"])
    token = csrf(client)

    client.post(f"/admin/pubs/{pub.id}/subscription",
                data={"csrf_token": token, "subscription_ref": "sub_12345678", "plan_status": "frozen"})
    client.post(f"/admin/pubs/{pub.id}/subscription",
                data={"csrf_token": token, "subscription_ref": "sub_12345678", "plan_status": "frozen"})
    client.post(f"/admin/pubs/{pub.id}/subscription", data={"csrf_token": token, "subscription_ref": ""})

    entries = db.query(AdminAudit).filter_by(target_model="pubs", target_id=pub.id).order_by(AdminAudit.id).all()
    assert [entry.action for entry in entries] == ["update", "update"]  # the unchanged save writes nothing
    assert entries[0].changes["subscription_ref"] == [None, "sub_12345678"]
    assert entries[0].changes["plan_status"] == ["active", "frozen"]
    assert entries[1].changes["subscription_ref"] == ["sub_12345678", None]
    assert entries[0].username == "boss"


def test_a_night_with_paid_tables_cannot_be_deleted_in_the_admin(client, db, world):
    pub = Pub(name="Irish Rover", slug="irish-rover", is_active=True)
    db.add(pub)
    db.flush()
    table = PubTable(pub_id=pub.id, label="T1", seats=6)
    db.add(table)
    db.flush()
    booking = TableBooking(event_id=world["event"], pub_table_id=table.id, status=bookings.PAID,
                           slot=f"{world['event']}:{table.id}", team_name="Guests", persons=4,
                           amount_cents=4000, pub_share_cents=3000, token_hash="h" * 64)
    db.add(booking)
    db.commit()
    login(client, world["boss"])
    token = csrf(client)

    refused = client.post(f"/admin/event/{world['event']}/delete", data={"csrf_token": token})
    assert refused.status_code == 409
    assert "Season plan" in refused.text
    assert db.query(Event).count() == 1 and db.query(TableBooking).count() == 1
    assert db.query(AdminAudit).filter_by(action="delete").count() == 0

    # A refunded table is still the payment record; a free reservation is not.
    booking.status = bookings.REFUNDED
    db.commit()
    assert client.post(f"/admin/event/{world['event']}/delete", data={"csrf_token": token}).status_code == 409
    booking.status = bookings.RESERVED
    db.commit()
    assert bookings.RESERVED not in bookings.MONEY


# --- configuration and tooling --------------------------------------------------------

def test_dotenv_is_read_before_the_database_url_is_built(tmp_path):
    """python-dotenv looks next to the code: a copy of the tree with its own .env proves the order."""
    (tmp_path / "app").symlink_to(APP_DIR, target_is_directory=True)
    (tmp_path / ".env").write_text("DATABASE_URL=sqlite:////tmp/ll-dotenv-test.db\n", encoding="utf-8")
    env = {key: value for key, value in os.environ.items()
           if key not in ("DATABASE_URL", "DB_DRIVER", "DB_HOST", "DB_NAME", "DB_USER", "DB_PASS", "DB_PORT")}
    env["PYTHONPATH"] = str(tmp_path)

    for module in ("app.db", "app.migrate"):
        result = subprocess.run(
            [sys.executable, "-c",
             f"import {module}; import app.db as d; print(d.engine.url.render_as_string(hide_password=False))"],
            cwd=str(tmp_path), env=env, capture_output=True, text=True, timeout=120,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip().endswith("sqlite:////tmp/ll-dotenv-test.db"), result.stdout

    # A real environment variable still wins over the file.
    env["DATABASE_URL"] = "sqlite:////tmp/ll-env-wins.db"
    result = subprocess.run(
        [sys.executable, "-c", "import app.db as d; print(d.engine.url.render_as_string(hide_password=False))"],
        cwd=str(tmp_path), env=env, capture_output=True, text=True, timeout=120,
    )
    assert result.stdout.strip().endswith("sqlite:////tmp/ll-env-wins.db"), result.stderr


def test_no_blank_swagger_pages_but_the_schema_stays():
    source = (APP_DIR / "main.py").read_text(encoding="utf-8")
    assert 'FastAPI(title="LeagueLedger", docs_url=None, redoc_url=None)' in source
    app = FastAPI(title="LeagueLedger", docs_url=None, redoc_url=None)
    paths = {route.path for route in app.routes}
    assert "/openapi.json" in paths and "/docs" not in paths and "/redoc" not in paths


def test_calendar_feed_follows_the_configured_zone(monkeypatch):
    night = {"uid": "n1@test", "start": datetime(2027, 1, 14, 19, 0), "all_day": False, "summary": "Quiz",
             "location": "", "description": "", "url": "", "cancelled": False}

    monkeypatch.delenv("TZ_LOCAL", raising=False)
    berlin = calendar_feed.build_calendar("Quiz", [night])
    assert "DTSTART;TZID=Europe/Berlin:20270114T190000" in berlin and "BEGIN:VTIMEZONE" in berlin
    assert calendar_feed.local_iso(night["start"]) == "2027-01-14T19:00:00+01:00"

    monkeypatch.setenv("TZ_LOCAL", "Europe/London")
    london = calendar_feed.build_calendar("Quiz", [night])
    assert "DTSTART:20270114T190000Z" in london and "DTEND:20270114T220000Z" in london
    assert "BEGIN:VTIMEZONE" not in london and "X-WR-TIMEZONE:Europe/London" in london
    assert calendar_feed.local_iso(night["start"]) == "2027-01-14T19:00:00+00:00"


def test_offline_check_ins_from_another_day_are_dropped():
    script = (APP_DIR / "static" / "js" / "pwa.js").read_text(encoding="utf-8")
    assert "!staleCheckin(item)" in script
    assert "item.path.startsWith('/checkin/')" in script


def test_dead_files_are_gone():
    for path in ("app/schemas.py", ".env.demo", "app/templates/profile.html", "app/templates/teams/edit_team.html",
                 "app/templates/teams/create_team.html", "app/templates/teams/join_requests.html"):
        assert not (ROOT / path).exists(), path
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    for dead in ("MAIL_USE_CREDENTIALS", "MAIL_VALIDATE_CERTS", "MH_STORAGE", "MH_UI_WEB_PATH"):
        assert dead not in compose
    assert not compose.lstrip().startswith("version:")


# --- admin lists read like a list, not like a table dump ----------------------

def test_admin_lists_show_names_instead_of_raw_ids_and_null(client, db, world):
    login(client, world["boss"])
    page = client.get("/admin/team_membership")
    assert page.status_code == 200
    # The foreign keys are links with the name of the row they point to.
    assert f'href="/admin/user/{world["anna"]}"' in page.text and ">anna</a>" in page.text
    assert f'href="/admin/team/{world["bears"]}"' in page.text and ">Quizzly Bears</a>" in page.text
    assert "FK:" not in page.text and "NULL" not in page.text
    users = client.get("/admin/user")
    # The list shows what matters; password hashes stay out of it (#335).
    assert users.status_code == 200 and "hashed_password" not in users.text and "Hashed Password" not in users.text
    assert "NULL" not in users.text


def test_admin_start_is_sorted_by_task_and_keeps_raw_data_folded(client, db, world):
    """#334: tasks first, raw tables in a folded block, the old numbers under /admin/stats."""
    login(client, world["boss"])
    home = client.get("/admin/", headers={"accept-language": "en"})
    assert home.status_code == 200
    text = home.text
    assert "What do you want to do?" in text
    for href in ("/quizmaster/setup", "/admin/pubs", "/admin/user", "/admin/leagues", "/admin/audit"):
        assert f'href="{href}"' in text, href
    assert text.index("What do you want to do?") < text.index('id="raw-data"')
    assert '<details id="raw-data"' in text and 'href="/admin/stats"' in text
    assert client.get("/admin/stats").status_code == 200
    login(client, world["anna"])
    assert client.get("/admin/stats").status_code == 403


def test_admin_user_list_can_be_searched_and_shows_roles(client, db, world):
    """#335: find a person by name or e-mail; wildcards in the search are literal."""
    db.add_all([User(username=f"player{n:02d}", email=f"p{n}@example.com", hashed_password="x") for n in range(12)])
    db.commit()
    login(client, world["boss"])
    page = client.get("/admin/user", headers={"accept-language": "en"}).text
    assert 'name="q"' in page and "Roles" in page and "Admin</span>" in page
    found = client.get("/admin/user?q=ANNA", headers={"accept-language": "en"}).text
    assert ">anna</a>" in found and "player00" not in found and "Team captain" in found
    by_mail = client.get("/admin/user?q=p7@example").text
    assert "player07" in by_mail and "player08" not in by_mail
    assert "player0" not in client.get("/admin/user?q=%25").text  # "%" is not a wildcard
    # The search term travels with the page links.
    paged = client.get("/admin/user?q=player&per_page=5").text
    assert "page=2&per_page=5&q=player" in paged


def test_admin_list_pages_are_in_a_fixed_order(client, db, world):
    db.add_all([User(username=f"player{n:02d}", email=f"p{n}@example.com", hashed_password="x") for n in range(12)])
    db.commit()
    login(client, world["boss"])
    first = client.get("/admin/user?page=1&per_page=5").text
    second = client.get("/admin/user?page=2&per_page=5").text
    assert "boss@example.com" in first and "player00" in first and "player01" in first
    assert "boss@example.com" not in second and "player02" in second and "player01" not in second


# --- join requests without mail: the captain finds them in the app -------------

def test_captain_sees_join_requests_on_team_page_and_dashboard(client, db, world):
    db.add(TeamJoinRequest(team_id=world["bears"], user_id=world["carl"], request_token="tok-3",
                           message="I play with Anna"))
    db.commit()

    # The requester sees that the request is on its way, but never its token.
    login(client, world["carl"])
    own = client.get(f"/teams/{world['bears']}", headers={"accept-language": "en"})
    assert "Your join request is with the team captain" in own.text
    assert "tok-3" not in own.text and "Request to join" not in own.text
    assert "join request" not in client.get("/dashboard/", headers={"accept-language": "en"}).text

    # A visitor sees nothing of it.
    client.cookies.clear()
    assert "tok-3" not in client.get(f"/teams/{world['bears']}").text

    login(client, world["anna"])
    dashboard_page = client.get("/dashboard/", headers={"accept-language": "en"})
    assert "1 join request(s) for Quizzly Bears" in dashboard_page.text
    assert f'/teams/{world["bears"]}#join-requests' in dashboard_page.text
    page = client.get(f"/teams/{world['bears']}", headers={"accept-language": "en"})
    assert "I play with Anna" in page.text
    assert "/teams/approve-request/tok-3" in page.text and "/teams/deny-request/tok-3" in page.text

    assert client.get("/teams/approve-request/tok-3").status_code == 200
    after = client.get(f"/teams/{world['bears']}")
    assert "tok-3" not in after.text


def test_team_page_shows_only_known_notices(client, world):
    login(client, world["carl"])
    known = client.get(f"/teams/{world['bears']}?message=Your+join+request+has+been+submitted+for+approval",
                       headers={"accept-language": "en"})
    assert 'role="status">Your join request has been submitted for approval' in known.text
    forged = client.get(f"/teams/{world['bears']}?message=Call+0900+now")
    assert "Call 0900 now" not in forged.text


def test_pages_get_the_signed_in_user_when_the_view_forgets_it():
    from types import SimpleNamespace

    from app.templates_config import _default_user

    user = SimpleNamespace(id=7, username="anna")
    request = SimpleNamespace(state=SimpleNamespace(user=user), session={"user_id": 7})
    forgot, chose_none = {"request": request}, {"request": request, "user": None}
    _default_user(request, forgot)
    _default_user(request, chose_none)
    assert forgot["user"] is user
    assert chose_none["user"] is None  # offline copies and the invitation register step stay signed out

    # Signed out inside the same request (logout, account deleted): nobody is shown as signed in.
    request.session.clear()
    after_logout = {"request": request}
    _default_user(request, after_logout)
    assert after_logout["user"] is None
