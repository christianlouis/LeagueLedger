#!/usr/bin/env python3
"""Audit log of administrative actions (#64): entries, redaction, /admin/audit, retention."""
import re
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

from app import admin_audit
from app import invitations as inv
from app.auth import middleware as auth_middleware
from app.auth.middleware import SessionAuthBackend
from app.db import get_db
from app.models import AdminAudit, Base, Invitation, League, LeagueQuizmaster, Pub, Team, User
from app.templates_config import templates
from app.views import admin, admin_leagues, admin_pubs, quizmaster, setup
from app.views import admin_audit as admin_audit_view

APP_DIR = Path(__file__).resolve().parents[3] / "app"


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
def people(db):
    boss = User(username="boss", email="boss@example.com", hashed_password="x", is_admin=True, is_verified=True)
    player = User(username="player", email="player@example.com", hashed_password="x")
    league = League(name="Irish Rover", slug="irish-rover", is_active=True)
    db.add_all([boss, player, league, League(name="Default League", slug="default", is_active=True)])
    db.commit()
    return {"boss": boss.id, "player": player.id, "league": league.id}


@pytest.fixture()
def client(session_factory, people, monkeypatch):
    monkeypatch.setitem(templates.env.globals, "is_quizmaster", lambda user_id: False)
    app = FastAPI()
    app.add_middleware(AuthenticationMiddleware, backend=SessionAuthBackend())
    app.add_middleware(SessionMiddleware, secret_key="test-secret")
    app.mount("/static", StaticFiles(directory=str(APP_DIR / "static")), name="static")
    app.include_router(setup.router)
    app.include_router(quizmaster.router, prefix="/quizmaster")
    app.include_router(admin_leagues.router, prefix="/admin/leagues")
    app.include_router(admin_pubs.router, prefix="/admin/pubs")
    app.include_router(admin_audit_view.router, prefix="/admin/audit")
    app.include_router(admin.router, prefix="/admin")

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

    for dependency in (get_db, admin.get_db, quizmaster.get_db):
        app.dependency_overrides[dependency] = _get_db
    return TestClient(app)


def login(client, user_id):
    client.get(f"/_test/login/{user_id}")


def token_of(page):
    return re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)


def entries(db, **filters):
    db.expire_all()
    return db.query(AdminAudit).filter_by(**filters).order_by(AdminAudit.id).all()


# --- helper ---------------------------------------------------------------------

@pytest.mark.parametrize("name", ["hashed_password", "password", "reset_token", "token_hash", "api_key",
                                  "client_secret", "code", "verification_code", "otp_secret", "salt"])
def test_secret_fields_are_redacted(name):
    assert admin_audit.is_secret_field(name)
    assert admin_audit.redact({name: "s3cr3t"}) == {name: "***"}
    assert admin_audit.redact({name: ["old", "new"]}) == {name: ["***", "***"]}
    assert admin_audit.redact({name: [None, "new"]}) == {name: [None, "***"]}


@pytest.mark.parametrize("name", ["username", "email", "qr_code_id", "hashtags", "is_admin", "name", "user_id"])
def test_ordinary_fields_stay_readable(name):
    assert not admin_audit.is_secret_field(name)


def test_values_are_json_safe_and_short():
    clean = admin_audit.redact({"when": datetime(2026, 12, 11, 20, 0), "blob": b"\x89PNG", "long": "x" * 500,
                                "nested": {"token": "abc", "ok": 1}})
    assert clean["when"] == "2026-12-11T20:00:00"
    assert clean["blob"] == "<binary>"
    assert len(clean["long"]) == admin_audit.MAX_VALUE_LENGTH
    assert clean["nested"] == {"token": "***", "ok": 1}
    assert admin_audit.redact({}) is None


def test_audit_joins_the_callers_transaction(db, people):
    league = League(name="Quiz Club", slug="quiz-club", is_active=True)
    db.add(league)
    admin_audit.audit(db, people["boss"], admin_audit.CREATE, league, {"name": [None, "Quiz Club"]})
    db.rollback()
    assert entries(db) == []


# --- generic admin CRUD ----------------------------------------------------------

def test_generic_crud_create_update_delete_are_logged_without_secrets(client, db, people):
    login(client, people["boss"])
    response = client.post("/admin/user/new", data={"username": "newbie", "email": "newbie@example.com",
                                                    "hashed_password": "$2b$12$supersecrethash"},
                           follow_redirects=False)
    assert response.status_code == 303
    created = entries(db, action="create", target_model="users")
    assert len(created) == 1
    entry = created[0]
    assert entry.user_id == people["boss"] and entry.username == "boss"
    assert entry.target_label == "newbie"
    assert entry.changes["username"] == [None, "newbie"]
    assert entry.changes["hashed_password"] == [None, "***"]
    newbie_id = entry.target_id

    response = client.post(f"/admin/user/{newbie_id}", data={"email": "changed@example.com",
                                                              "hashed_password": "$2b$12$othersecret"},
                           follow_redirects=False)
    assert response.status_code == 303
    (update,) = entries(db, action="update", target_model="users")
    assert update.changes["email"] == ["newbie@example.com", "changed@example.com"]
    assert update.changes["hashed_password"] == ["***", "***"]

    response = client.get(f"/admin/user/{newbie_id}/delete", follow_redirects=False)
    assert response.status_code == 303
    (delete,) = entries(db, action="delete", target_model="users")
    assert delete.target_id == newbie_id and delete.changes["username"] == ["newbie", None]
    every = " ".join(str(row.changes) for row in entries(db))
    assert "supersecret" not in every and "othersecret" not in every


def test_deleting_a_user_keeps_their_entries_with_null_user(client, db, people):
    other = User(username="second-admin", email="second@example.com", is_admin=True)
    db.add(other)
    db.commit()
    other_id = other.id
    login(client, other_id)
    client.post(f"/admin/league/{people['league']}", data={"description": "Tuesdays"}, follow_redirects=False)
    assert entries(db, user_id=other_id)

    login(client, people["boss"])
    assert client.get(f"/admin/user/{other_id}/delete", follow_redirects=False).status_code == 303
    assert db.get(User, other_id) is None
    kept = entries(db, username="second-admin")
    assert kept and all(row.user_id is None for row in kept)
    page = client.get("/admin/audit?lang=en&user=second-admin")
    assert "second-admin" in page.text and "account deleted" in page.text


def test_role_rows_in_generic_admin_are_grants_and_revokes(client, db, people):
    login(client, people["boss"])
    client.post("/admin/league_quizmaster/new",
                data={"league_id": str(people["league"]), "user_id": str(people["player"]), "venue": "Irish Rover"},
                follow_redirects=False)
    (grant,) = entries(db, action="role_grant")
    client.get(f"/admin/league_quizmaster/{grant.target_id}/delete", follow_redirects=False)
    assert len(entries(db, action="role_revoke")) == 1


# --- leagues, pubs ----------------------------------------------------------------

def test_league_create_archive_restore_are_logged(client, db, people):
    login(client, people["boss"])
    token = token_of(client.get("/admin/leagues/new"))
    client.post("/admin/leagues/new", data={"name": "Quiz Club", "slug": "quiz-club", "csrf_token": token},
                follow_redirects=False)
    (created,) = entries(db, action="create", target_model="leagues")
    assert created.target_label == "Quiz Club"
    client.post(f"/admin/leagues/{created.target_id}/archive", data={"csrf_token": token}, follow_redirects=False)
    client.post(f"/admin/leagues/{created.target_id}/restore", data={"csrf_token": token}, follow_redirects=False)
    assert entries(db, action="archive")[0].changes == {"is_active": [True, False]}
    assert entries(db, action="restore")[0].changes == {"is_active": [False, True]}


def test_pub_publican_grant_and_revoke_are_logged(client, db, people):
    pub = Pub(name="Irish Rover", slug="irish-rover-pub", is_active=True)
    db.add(pub)
    db.commit()
    pub_id = pub.id
    login(client, people["boss"])
    token = token_of(client.get(f"/admin/pubs/{pub_id}"))
    client.post(f"/admin/pubs/{pub_id}/publicans", data={"identifier": "player", "csrf_token": token},
                follow_redirects=False)
    (grant,) = entries(db, action="role_grant", target_model="pub_publicans")
    assert grant.changes == {"role": "pub_publican", "pub_id": pub_id, "user_id": people["player"]}
    assert grant.target_label == "player @ Irish Rover"
    client.post(f"/admin/pubs/{pub_id}/publicans/{grant.target_id}/delete", data={"csrf_token": token},
                follow_redirects=False)
    assert len(entries(db, action="role_revoke", target_model="pub_publicans")) == 1


# --- setup, quizmaster rights, merge, invitations ----------------------------------

def test_setup_elevation_is_logged(client, db, people, monkeypatch):
    owner = User(username="owner", email="owner@example.com", is_verified=True)
    db.add(owner)
    db.commit()
    monkeypatch.setenv("ADMIN_EMAIL", "owner@example.com")
    login(client, owner.id)
    assert client.post("/setup/elevate").json()["success"] is True
    (entry,) = entries(db, action="elevate")
    assert entry.user_id == owner.id and entry.changes == {"is_admin": [False, True]}


def test_venue_quizmaster_grant_and_team_merge_are_logged(client, db, people):
    login(client, people["boss"])
    league_id = people["league"]
    page = client.get(f"/quizmaster/venue?league_id={league_id}&venue=Irish%20Rover")
    token = token_of(page)
    client.post("/quizmaster/venue/quizmasters", data={
        "csrf_token": token, "league_id": str(league_id), "venue": "Irish Rover", "account": "player",
        "can_merge_teams": "1"}, follow_redirects=False)
    (grant,) = entries(db, action="role_grant", target_model="league_quizmasters")
    assert grant.changes["can_merge_teams"] is True and grant.changes["user_id"] == people["player"]

    keep, dup = Team(name="Quizzly Bears", league_id=league_id), Team(name="Quizzly Bärs", league_id=league_id)
    db.add_all([keep, dup])
    db.commit()
    keep_id, dup_id = keep.id, dup.id
    response = client.post("/quizmaster/teams/merge",
                           data={"csrf_token": token, "source_id": str(dup_id), "target_id": str(keep_id)},
                           follow_redirects=False)
    assert response.status_code == 303
    (merge,) = entries(db, action="merge")
    assert merge.target_id == keep_id
    assert merge.changes["merged_team_id"] == dup_id and merge.changes["merged_team_name"] == "Quizzly Bärs"


def test_invitation_send_revoke_and_accept_are_logged_without_token(db, people):
    boss, player = db.get(User, people["boss"]), db.get(User, people["player"])
    sent = inv.create_link(db, boss, "Neil", inv.ROLE_QUIZMASTER, league_id=people["league"], venue="Irish Rover")
    db.commit()
    (invite,) = entries(db, action="invite")
    assert invite.target_model == "invitations" and invite.target_label == "Neil"
    assert invite.changes["role"] == "quizmaster" and invite.changes["link"] is True
    assert sent.token not in str(invite.changes) and "token_hash" not in invite.changes

    invitation = db.get(Invitation, sent.invitation.id)
    assert inv.redeem(db, invitation, player) is True
    db.commit()
    (grant,) = entries(db, action="role_grant")
    assert grant.user_id == people["player"] and grant.changes["invited_by"] == people["boss"]
    assert db.query(LeagueQuizmaster).count() == 1

    other = inv.create_link(db, boss, "Ralf", inv.ROLE_QUIZMASTER, league_id=people["league"], venue="Irish Rover")
    db.commit()
    inv.revoke(db, boss, db.get(Invitation, other.invitation.id))
    db.commit()
    (revoke,) = entries(db, action="invite_revoke")
    assert revoke.target_id == other.invitation.id


# --- /admin/audit ------------------------------------------------------------------

def _seed(db, people):
    for index, (action, model) in enumerate([("create", "leagues"), ("update", "pubs"), ("delete", "teams")]):
        db.add(AdminAudit(created_at=datetime(2026, 12, 1 + index, 12), user_id=people["boss"], username="boss",
                          action=action, target_model=model, target_id=index + 1, target_label=f"Thing {index}",
                          changes={"name": ["old", "new"]}))
    db.add(AdminAudit(created_at=datetime(2026, 12, 5, 12), user_id=None, username="ghost", action="merge",
                      target_model="teams", target_id=9, target_label="Merged"))
    db.commit()


def test_audit_page_is_for_admins_only(client, db, people):
    assert client.get("/admin/audit", follow_redirects=False).status_code == 303  # anonymous: to the login
    login(client, people["player"])
    assert client.get("/admin/audit").status_code == 403


def test_audit_page_lists_and_filters(client, db, people):
    _seed(db, people)
    login(client, people["boss"])
    page = client.get("/admin/audit?lang=en")
    assert page.status_code == 200
    assert "Audit log" in page.text and "Thing 0" in page.text and "old → new" in page.text
    assert "Thing 0" not in client.get("/admin/audit?action=update").text
    assert "Thing 1" in client.get("/admin/audit?action=update").text
    teams = client.get("/admin/audit?model=teams").text
    assert "Thing 2" in teams and "Merged" in teams and "Thing 1" not in teams
    ghost = client.get("/admin/audit?user=gho").text
    assert "Merged" in ghost and "Thing 0" not in ghost
    by_id = client.get(f"/admin/audit?user={people['boss']}").text
    assert "Thing 0" in by_id and "Merged" not in by_id
    dated = client.get("/admin/audit?date_from=2026-12-02&date_to=2026-12-02").text
    assert "Thing 1" in dated and "Thing 0" not in dated and "Thing 2" not in dated
    assert client.get("/admin/audit?date_from=not-a-date").status_code == 200


def test_audit_page_paginates(client, db, people):
    for index in range(admin_audit_view.PER_PAGE + 5):
        db.add(AdminAudit(created_at=datetime(2026, 1, 1) + timedelta(minutes=index), username="boss",
                          action="update", target_model="leagues", target_label=f"Row {index:03d}"))
    db.commit()
    login(client, people["boss"])
    first = client.get("/admin/audit?lang=en").text
    assert "Row 054" in first and "Row 004" not in first
    assert "page=2" in first
    second = client.get("/admin/audit?page=2&lang=en").text
    assert "Row 004" in second and "Row 054" not in second


# --- retention --------------------------------------------------------------------

def test_prune_removes_entries_older_than_the_retention(db, people):
    now = datetime(2026, 12, 11)
    db.add_all([
        AdminAudit(created_at=now - timedelta(days=400), username="boss", action="update", target_model="leagues"),
        AdminAudit(created_at=now - timedelta(days=366), username="boss", action="update", target_model="leagues"),
        AdminAudit(created_at=now - timedelta(days=10), username="boss", action="update", target_model="leagues"),
    ])
    db.commit()
    assert admin_audit.prune(db, now=now) == 2
    assert [row.created_at for row in entries(db)] == [now - timedelta(days=10)]


def test_prune_cli(monkeypatch, session_factory, capsys):
    import app.db

    monkeypatch.setattr(app.db, "SessionLocal", session_factory)
    db = session_factory()
    db.add(AdminAudit(created_at=datetime(2000, 1, 1), username="boss", action="update", target_model="leagues"))
    db.commit()
    db.close()
    assert admin_audit.main(["prune", "--days", "30"]) == 0
    assert "Pruned 1" in capsys.readouterr().out
