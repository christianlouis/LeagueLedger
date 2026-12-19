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
from app.models import AdminAudit, Base, Event, Invitation, League, LeagueQuizmaster, Pub, QRCode, Team, User
from app.templates_config import templates
from app.views import admin, admin_leagues, admin_pubs, qr, quizmaster, schedule, setup
from app.views import admin_audit as admin_audit_view
from app.views import auth as auth_view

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
    app.include_router(qr.router, prefix="/qr")
    app.include_router(qr.public_router, prefix="/qr")
    app.include_router(schedule.router, prefix="/quizmaster/schedule")
    app.include_router(auth_view.router, prefix="/auth")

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

    for dependency in (get_db, admin.get_db, quizmaster.get_db, qr.get_db, schedule.get_db):
        app.dependency_overrides[dependency] = _get_db
    return TestClient(app)


def login(client, user_id):
    client.get(f"/_test/login/{user_id}")


def token_of(page):
    return re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)


def csrf(client):
    """The session's admin CSRF token (generic admin, QR pages and leagues share it)."""
    return token_of(client.get("/admin/leagues/new"))


def admin_delete(client, model, record_id):
    token = token_of(client.get(f"/admin/{model}"))
    return client.post(f"/admin/{model}/{record_id}/delete", data={"csrf_token": token}, follow_redirects=False)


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


def test_email_addresses_are_masked():
    assert admin_audit.mask_email("alice@example.de") == "a***@example.de"
    assert admin_audit.redact({"email": ["alice@example.de", None], "contact_email": "bob@example.de"}) == {
        "email": ["a***@example.de", None], "contact_email": "b***@example.de"}
    assert admin_audit.redact({"nested": {"email": "carl@example.de"}}) == {"nested": {"email": "c***@example.de"}}


def test_labels_never_carry_email_or_user_names(db, people):
    invitation = Invitation(id=7, email="alice@example.de", role="quizmaster", token_hash="h" * 64,
                            expires_at=datetime(2027, 1, 1), label="Alice Example")
    assert admin_audit.label_of(invitation) == "Einladung #7 (a***@example.de)"
    link = Invitation(id=8, role="quizmaster", token_hash="i" * 64, expires_at=datetime(2027, 1, 1), label="Neil")
    assert admin_audit.label_of(link) == "Einladung #8"
    player = db.get(User, people["player"])
    assert admin_audit.label_of(player) == f"User #{player.id}"
    entry = admin_audit.audit(db, people["boss"], admin_audit.UPDATE, player,
                              {"email": ["a@x.de", "b@x.de"], "first_name": [None, "Pat"], "is_active": [True, False],
                               "language": ["de", "en"]})
    assert entry.target_label == f"User #{player.id}"
    assert entry.changes == {"is_active": [True, False], "language": ["de", "en"]}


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
    response = client.post("/admin/user/new", data={"csrf_token": csrf(client), "username": "newbie", "email": "newbie@example.com",
                                                    "hashed_password": "$2b$12$supersecrethash"},
                           follow_redirects=False)
    assert response.status_code == 303
    created = entries(db, action="create", target_model="users")
    assert len(created) == 1
    entry = created[0]
    assert entry.user_id == people["boss"] and entry.username == "boss"
    newbie_id = entry.target_id
    # User accounts: no names, no addresses, no hashes; only the allow-listed fields
    assert entry.target_label == f"User #{newbie_id}"
    assert set(entry.changes) <= set(admin_audit.USER_FIELDS)
    assert "newbie" not in str(entry.changes) and "hashed_password" not in entry.changes

    response = client.post(f"/admin/user/{newbie_id}", data={"csrf_token": csrf(client), "email": "changed@example.com",
                                                              "hashed_password": "$2b$12$othersecret"},
                           follow_redirects=False)
    assert response.status_code == 303
    (update,) = entries(db, action="update", target_model="users")
    assert update.target_label == f"User #{newbie_id}"
    assert not update.changes  # only e-mail and password changed: nothing non-personal to keep

    response = admin_delete(client, "user", newbie_id)
    assert response.status_code == 303
    (delete,) = entries(db, action="delete", target_model="users")
    assert delete.target_id == newbie_id and delete.target_label == f"User #{newbie_id}"
    every = " ".join(f"{row.target_label} {row.changes}" for row in entries(db))
    assert "supersecret" not in every and "othersecret" not in every
    assert "newbie" not in every and "example.com" not in every


def test_deleting_a_user_keeps_their_entries_with_null_user(client, db, people):
    other = User(username="second-admin", email="second@example.com", is_admin=True)
    db.add(other)
    db.commit()
    other_id = other.id
    login(client, other_id)
    client.post(f"/admin/league/{people['league']}", data={"csrf_token": csrf(client), "description": "Tuesdays"}, follow_redirects=False)
    assert entries(db, user_id=other_id)

    login(client, people["boss"])
    assert admin_delete(client, "user", other_id).status_code == 303
    assert db.get(User, other_id) is None
    assert entries(db, username="second-admin") == []
    kept = entries(db, username=f"deleted_user_{other_id}")
    assert kept and all(row.user_id is None for row in kept)
    page = client.get(f"/admin/audit?lang=en&user=deleted_user_{other_id}")
    assert f"deleted_user_{other_id}" in page.text and "account deleted" in page.text
    assert "second-admin" not in page.text


def test_toggling_is_admin_in_generic_admin_is_elevate_and_demote(client, db, people):
    login(client, people["boss"])
    player = people["player"]
    client.post(f"/admin/user/{player}", data={"csrf_token": csrf(client), "is_admin": "true", "language": "en"}, follow_redirects=False)
    (elevate,) = entries(db, action="elevate")
    assert elevate.target_id == player and elevate.changes == {"is_admin": [False, True]}
    (update,) = entries(db, action="update", target_model="users")
    assert update.changes == {"language": [None, "en"]}
    client.post(f"/admin/user/{player}", data={"csrf_token": csrf(client), "is_admin": "false"}, follow_redirects=False)
    (demote,) = entries(db, action="demote")
    assert demote.changes == {"is_admin": [True, False]} and demote.target_label == f"User #{player}"
    assert len(entries(db, action="update", target_model="users")) == 1


def test_admin_user_delete_scrubs_entries_about_and_by_the_account(client, db, people):
    player = db.get(User, people["player"])
    # Older entries written before minimisation (or by hand) still carry personal data
    db.add(AdminAudit(created_at=datetime(2026, 12, 1), user_id=player.id, username="player", action="merge",
                      target_model="teams", target_id=1, target_label="Team"))
    db.add(AdminAudit(created_at=datetime(2026, 12, 1), user_id=people["boss"], username="boss", action="update",
                      target_model="users", target_id=player.id, target_label="player",
                      changes={"email": ["player@example.com", "p2@example.com"], "is_verified": [False, True]}))
    db.add(AdminAudit(created_at=datetime(2026, 12, 1), user_id=people["boss"], username="boss",
                      action="role_grant", target_model="league_quizmasters", target_id=3,
                      target_label="player @ Irish Rover / Irish Rover", changes={"user_id": player.id}))
    db.commit()
    player_id = player.id
    login(client, people["boss"])
    assert admin_delete(client, "user", player_id).status_code == 303
    rows = entries(db)
    by_player = [row for row in rows if row.action == "merge"]
    assert by_player[0].user_id is None and by_player[0].username == f"deleted_user_{player_id}"
    about = [row for row in rows if row.target_model == "users" and row.target_id == player_id]
    assert {row.action for row in about} == {"update", "delete"}
    assert all(row.target_label == f"User #{player_id}" for row in about)
    assert [row.changes for row in about if row.action == "update"] == [{"is_verified": [False, True]}]
    (grant,) = [row for row in rows if row.action == "role_grant"]
    assert grant.target_label == f"User #{player_id} @ Irish Rover / Irish Rover"
    every = " ".join(f"{row.username} {row.target_label} {row.changes}" for row in rows)
    assert "player@" not in every and "p2@" not in every and "player @" not in every
    assert "boss" in every  # other accounts are untouched


def test_self_delete_anonymises_the_users_entries(client, db, people):
    player = db.get(User, people["player"])
    admin_audit.audit(db, player, admin_audit.MERGE, None, {"merged_team_id": 1}, model="teams", target_id=1)
    admin_audit.audit(db, people["boss"], admin_audit.UPDATE, player, {"is_verified": [False, True]})
    db.add(AdminAudit(created_at=datetime(2026, 12, 1), user_id=people["boss"], username="boss", action="update",
                      target_model="users", target_id=player.id, target_label="player",
                      changes={"username": ["player", "player2"]}))
    db.commit()
    player_id = player.id
    login(client, player_id)
    assert client.post("/auth/delete-account").status_code == 200
    rows = entries(db)
    (merge,) = [row for row in rows if row.action == "merge"]
    assert merge.username == f"deleted_user_{player_id}" and merge.user_id == player_id
    about = [row for row in rows if row.target_model == "users"]
    assert all(row.target_label == f"User #{player_id}" for row in about)
    assert [row.changes for row in about] == [{"is_verified": [False, True]}, None]
    assert "player" not in " ".join(f"{row.username} {row.target_label} {row.changes}" for row in rows)


def test_role_rows_in_generic_admin_are_grants_and_revokes(client, db, people):
    login(client, people["boss"])
    client.post("/admin/league_quizmaster/new",
                data={"csrf_token": csrf(client), "league_id": str(people["league"]), "user_id": str(people["player"]), "venue": "Irish Rover"},
                follow_redirects=False)
    (grant,) = entries(db, action="role_grant")
    admin_delete(client, "league_quizmaster", grant.target_id)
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
    # The token of the "add directly" form; the invitation form above it has its own.
    token = re.search(r'name="csrf_token" value="([^"]+)"', page.text.split('id="add-quizmaster"')[1]).group(1)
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
    assert invite.target_model == "invitations" and invite.target_label == f"Einladung #{sent.invitation.id}"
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


def test_qr_sets_codes_generate_and_admin_links_are_logged(client, db, people):
    league_id = people["league"]
    night = Event(league_id=league_id, name="Quiz", event_date=datetime(2026, 12, 15, 20))
    db.add(night)
    db.commit()
    night_id = night.id
    login(client, people["boss"])
    created = client.post("/qr/sets", data={"csrf_token": csrf(client), "name": "Dezember", "league_id": str(league_id)}).json()
    set_id = created["id"]
    code = client.post(f"/qr/sets/{set_id}/codes", data={"csrf_token": csrf(client), "title": "Bonus", "points": "5"}).json()
    token = token_of(client.get("/admin/leagues/new"))
    assert client.post(f"/qr/generate/50?league_id={league_id}", data={"csrf_token": token}).status_code == 200
    assert client.get(f"/qr/sets/{set_id}/generate-admin").status_code == 200
    admin_code = qr.make_admin_code(set_id)
    client.post(f"/qr/admin-link/{admin_code}", data={"event_id": str(night_id)})

    (qr_set,) = entries(db, action="create", target_model="qr_sets")
    assert qr_set.target_id == set_id and qr_set.target_label == "Dezember"
    codes = entries(db, action="create", target_model="qr_codes")
    assert len(codes) == 2 and codes[0].target_label == "Bonus"
    assert all(row.changes["code"] == [None, "***"] for row in codes)
    every = " ".join(str(row.changes) for row in entries(db))
    assert code["code"] not in every
    for row in db.query(QRCode).all():
        assert row.code not in every
    (issued,) = entries(db, action="admin_link")
    assert issued.target_id == set_id and admin_code not in str(issued.changes)
    (linked,) = entries(db, action="link")
    assert linked.changes == {"event_id": [None, night_id], "codes": 1}
    assert all(row.user_id == people["boss"] for row in entries(db))


def test_venue_rename_is_logged(client, db, people):
    league_id = people["league"]
    db.add_all([Event(league_id=league_id, name="Quiz", location="Irish Rover, Großneumarkt 8",
                      event_date=datetime(2026, 12, 15 + day, 20)) for day in range(2)])
    db.commit()
    login(client, people["boss"])
    token = token_of(client.get(f"/quizmaster/schedule?league_id={league_id}"))
    response = client.post("/quizmaster/schedule/rename-venue", data={
        "csrf_token": token, "league_id": str(league_id), "old_venue": "Irish Rover, Großneumarkt 8",
        "new_venue": "Irish Rover"}, follow_redirects=False)
    assert response.status_code == 303
    (entry,) = entries(db, action="rename")
    assert entry.target_model == "leagues" and entry.target_id == league_id
    assert entry.changes == {"venue": ["Irish Rover, Großneumarkt 8", "Irish Rover"], "nights": 2}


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


# --- #299: CSRF, checkboxes, team delete, QR sets ---------------------------------

def test_generic_admin_create_and_update_need_the_csrf_token(client, db, people):
    login(client, people["boss"])
    assert client.post("/admin/league/new", data={"name": "Sneaky", "slug": "sneaky"},
                       follow_redirects=False).status_code == 403
    assert client.post(f"/admin/league/{people['league']}", data={"description": "Hacked"},
                       follow_redirects=False).status_code == 403
    db.expire_all()
    assert db.query(League).filter_by(slug="sneaky").first() is None
    assert db.get(League, people["league"]).description != "Hacked"


def test_generic_admin_form_can_switch_a_checkbox_off(client, db, people):
    login(client, people["boss"])
    form = client.get(f"/admin/user/{people['player']}")
    assert 'type="hidden" name="is_active" value="False"' in form.text
    # What the browser sends for an unticked box: only the hidden "False"
    client.post(f"/admin/user/{people['player']}",
                data={"csrf_token": token_of(form), "is_active": "False"}, follow_redirects=False)
    db.expire_all()
    assert db.get(User, people["player"]).is_active is False
    # Ticked: hidden "False" first, then the checkbox's "True"; the last one wins
    client.post(f"/admin/user/{people['player']}",
                data={"csrf_token": token_of(form), "is_active": ["False", "True"]}, follow_redirects=False)
    db.expire_all()
    assert db.get(User, people["player"]).is_active is True


def test_last_active_admin_cannot_be_switched_off(client, db, people):
    login(client, people["boss"])
    for field in ("is_admin", "is_active"):
        response = client.post(f"/admin/user/{people['boss']}", data={"csrf_token": csrf(client), field: "False"},
                               follow_redirects=False)
        assert response.status_code == 400
    db.expire_all()
    boss = db.get(User, people["boss"])
    assert boss.is_admin is True and boss.is_active is True
    assert entries(db, action="demote") == []

    # With a second active admin the first one may go
    client.post(f"/admin/user/{people['player']}", data={"csrf_token": csrf(client), "is_admin": "True"},
                follow_redirects=False)
    response = client.post(f"/admin/user/{people['boss']}", data={"csrf_token": csrf(client), "is_admin": "False"},
                           follow_redirects=False)
    assert response.status_code == 303
    db.expire_all()
    assert db.get(User, people["boss"]).is_admin is False


def test_new_record_form_preticks_columns_that_default_to_true(client, people):
    login(client, people["boss"])
    form = client.get("/admin/user/new").text
    active = re.search(r'<input type="checkbox" id="is_active"[^>]*>', form, re.S).group(0)
    admin_box = re.search(r'<input type="checkbox" id="is_admin"[^>]*>', form, re.S).group(0)
    assert "checked" in active and "checked" not in admin_box


def test_team_with_results_cannot_be_deleted_only_merged(client, db, people):
    """League history never disappears by one click; PostgreSQL answered 500 before (#299)."""
    from app.models import EventResult
    team = Team(name="Quizzly Bears", league_id=people["league"])
    other = Team(name="Les Quizerables", league_id=people["league"])
    night = Event(league_id=people["league"], name="Quiz", event_date=datetime(2026, 12, 1, 20))
    db.add_all([team, other, night])
    db.commit()
    db.add_all([EventResult(event_id=night.id, team_id=team.id, points=10),
                EventResult(event_id=night.id, team_id=other.id, points=8)])
    db.commit()
    team_id, other_id = team.id, other.id
    login(client, people["boss"])
    response = admin_delete(client, "team", team_id)
    assert response.status_code == 409 and "Merge" in response.text
    db.expire_all()
    assert db.get(Team, team_id) is not None
    assert db.query(EventResult).count() == 2
    assert entries(db, action="delete", target_model="teams") == []

    # Without results the team goes, the other team's results stay
    db.query(EventResult).filter_by(team_id=team_id).delete()
    db.commit()
    assert admin_delete(client, "team", team_id).status_code == 303
    db.expire_all()
    assert db.get(Team, team_id) is None
    assert db.query(EventResult).filter_by(team_id=other_id).count() == 1
    assert len(entries(db, action="delete", target_model="teams")) == 1


def test_qr_set_and_code_creation_need_the_csrf_token(client, db, people):
    login(client, people["boss"])
    assert client.post("/qr/sets", data={"name": "Sneaky", "league_id": str(people["league"])}).status_code == 403
    set_id = client.post("/qr/sets", data={"csrf_token": csrf(client), "name": "Ok",
                                           "league_id": str(people["league"])}).json()["id"]
    assert client.post(f"/qr/sets/{set_id}/codes", data={"title": "Sneaky", "points": "5"}).status_code == 403
    db.expire_all()
    assert db.query(QRCode).count() == 0
    # The pages carry the token in both forms
    assert 'name="csrf_token"' in client.get("/qr/").text
    assert client.get(f"/qr/sets/{set_id}").text.count('name="csrf_token"') == 2


def test_browser_form_posts_to_qr_sets_land_on_the_set_page(client, db, people):
    login(client, people["boss"])
    html = {"Accept": "text/html,application/xhtml+xml"}
    created = client.post("/qr/sets", headers=html, follow_redirects=False,
                          data={"csrf_token": csrf(client), "name": "Abend", "league_id": str(people["league"])})
    assert created.status_code == 303 and re.fullmatch(r"/qr/sets/\d+", created.headers["location"])
    added = client.post(created.headers["location"] + "/codes", headers=html, follow_redirects=False,
                        data={"csrf_token": csrf(client), "title": "Bonus", "points": "5"})
    assert added.status_code == 303 and added.headers["location"] == created.headers["location"]


def test_achievement_only_code_is_stored_without_points_and_bad_points_are_refused(client, db, people):
    login(client, people["boss"])
    set_id = client.post("/qr/sets", data={"csrf_token": csrf(client), "name": "Abend",
                                           "league_id": str(people["league"])}).json()["id"]
    client.post(f"/qr/sets/{set_id}/codes", data={"csrf_token": csrf(client), "title": "Estimate", "points": "25",
                                                  "achievement_name": "Closest Guess", "is_achievement_only": "on"})
    db.expire_all()
    code = db.query(QRCode).filter_by(qr_set_id=set_id).one()
    assert code.is_achievement_only is True and code.points == 0
    for bad in ("abc", "-5", "nan", "inf"):
        assert client.post(f"/qr/sets/{set_id}/codes",
                           data={"csrf_token": csrf(client), "title": "Bad", "points": bad}).status_code == 400
    assert db.query(QRCode).filter_by(qr_set_id=set_id).count() == 1


def test_deleting_a_qr_set_removes_unused_codes_and_keeps_redeemed_ones(client, db, people):
    from app.models import QRRedemption, QRSet
    login(client, people["boss"])
    set_id = client.post("/qr/sets", data={"csrf_token": csrf(client), "name": "Weg damit",
                                           "league_id": str(people["league"])}).json()["id"]
    for title in ("Unused", "Redeemed", "Legacy used"):
        client.post(f"/qr/sets/{set_id}/codes", data={"csrf_token": csrf(client), "title": title, "points": "5"})
    other_set = client.post("/qr/sets", data={"csrf_token": csrf(client), "name": "Bleibt",
                                              "league_id": str(people["league"])}).json()["id"]
    client.post(f"/qr/sets/{other_set}/codes", data={"csrf_token": csrf(client), "title": "Other", "points": "5"})
    team = Team(name="Quizzly Bears", league_id=people["league"])
    db.add(team)
    db.commit()
    db.expire_all()
    codes = {code.title: code for code in db.query(QRCode).filter_by(qr_set_id=set_id)}
    redeemed_id, legacy_id, unused_id = codes["Redeemed"].id, codes["Legacy used"].id, codes["Unused"].id
    db.add(QRRedemption(qr_code_id=redeemed_id, code=codes["Redeemed"].code, team_id=team.id,
                        user_id=people["player"], league_id=people["league"], points=5, source="qr"))
    codes["Legacy used"].used = True  # redeemed before qr_redemptions existed
    db.commit()

    page = client.get(f"/qr/sets/{set_id}")
    assert f'action="/qr/sets/{set_id}/delete"' in page.text and "will be implemented" not in page.text
    assert client.post(f"/qr/sets/{set_id}/delete", data={}).status_code == 403
    assert client.post("/qr/sets/99999/delete", data={"csrf_token": csrf(client)}).status_code == 404

    response = client.post(f"/qr/sets/{set_id}/delete", data={"csrf_token": csrf(client)}, follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == f"/qr/?league_id={people['league']}"
    db.expire_all()
    assert db.get(QRSet, set_id) is None
    assert db.get(QRCode, unused_id) is None
    assert db.get(QRCode, redeemed_id).qr_set_id is None and db.get(QRCode, legacy_id).qr_set_id is None
    assert db.query(QRRedemption).filter_by(qr_code_id=redeemed_id).count() == 1  # the points stay
    assert db.get(QRSet, other_set) is not None and db.query(QRCode).filter_by(qr_set_id=other_set).count() == 1
    (entry,) = entries(db, action="delete", target_model="qr_sets")
    assert entry.changes["codes_deleted"] == [1, None] and entry.changes["codes_kept"] == [2, None]


def test_qr_codes_link_to_the_configured_base_url_or_the_request_host(client, db, people, monkeypatch):
    """No foreign default host any more (#299): unconfigured installations link to themselves."""
    seen = []
    monkeypatch.setattr(qr.qrcode, "make", lambda url: seen.append(url) or _FakeImage())
    login(client, people["boss"])
    set_id = client.post("/qr/sets", data={"csrf_token": csrf(client), "name": "Abend",
                                           "league_id": str(people["league"])}).json()["id"]
    monkeypatch.delenv("LEAGUELEDGER_BASE_URL", raising=False)
    monkeypatch.delenv("APP_BASE_URL", raising=False)
    assert client.get("/qr/code/abc").status_code == 200
    assert client.get(f"/qr/sets/{set_id}/generate-admin").status_code == 200
    monkeypatch.setenv("LEAGUELEDGER_BASE_URL", "https://quiz.example.org/")
    assert client.get("/qr/code/abc").status_code == 200
    assert seen[0] == "http://testserver/redeem/abc"
    assert seen[1].startswith("http://testserver/qr/admin-link/admin-")
    assert seen[2] == "https://quiz.example.org/redeem/abc"
    assert "rover.leagueledger.net" not in "".join(seen)


class _FakeImage:
    def save(self, buffer, format=None):
        buffer.write(b"png")
