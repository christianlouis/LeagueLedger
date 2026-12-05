#!/usr/bin/env python3
"""E-mail invitations to the quizmaster and publican roles (#214)."""
import re
import secrets
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlencode

import pytest
from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.middleware.authentication import AuthenticationMiddleware
from starlette.middleware.sessions import SessionMiddleware

from app import invitations as inv
from app.auth import middleware as auth_middleware
from app.auth.middleware import SessionAuthBackend
from app.db import get_db
from app.models import Base, Invitation, League, LeagueQuizmaster, Pub, PubPublican, User, VenuePublican
from app.templates_config import templates
from app.utils import mail
from app.views import admin_leagues, admin_pubs, invitations, quizmaster

APP_DIR = Path(__file__).resolve().parents[3] / "app"
# Generated per run so no fixed credential-looking string sits in the repo.
PASSWORD = "Qm!" + secrets.token_hex(6) + "Z9"


@pytest.fixture()
def session_factory(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    monkeypatch.setattr(auth_middleware, "SessionLocal", factory)
    monkeypatch.setitem(templates.env.globals, "is_quizmaster", lambda user_id: False)
    invitations.accept_limiter.reset()
    return factory


@pytest.fixture()
def db(session_factory):
    session = session_factory()
    yield session
    session.close()


@pytest.fixture()
def world(db):
    admin = User(username="admin", email="admin@example.com", hashed_password="x", is_admin=True, is_active=True)
    ralf = User(username="ralf", email="ralf@example.com", hashed_password="x", is_active=True, is_verified=True)
    other = User(username="other", email="other@example.com", hashed_password="x", is_active=True)
    db.add_all([admin, ralf, other])
    db.flush()
    pub = Pub(name="Irish Rover", slug="irish-rover", is_active=True)
    db.add(pub)
    db.flush()
    league = League(name="Rover League", slug="rover", is_active=True, pub_id=pub.id)
    second = League(name="Other League", slug="other", is_active=True)
    db.add_all([league, second])
    db.flush()
    db.add(PubPublican(pub_id=pub.id, user_id=ralf.id))
    db.commit()
    return {"admin": admin.id, "ralf": ralf.id, "other": other.id, "pub": pub.id, "league": league.id,
            "second": second.id}


@pytest.fixture()
def outbox(monkeypatch):
    sent = []

    async def fake_send(email_to, subject, html_content, plain_text_content=None):
        sent.append({"to": email_to, "subject": subject, "html": html_content, "text": plain_text_content})
        return True

    monkeypatch.setattr(mail, "_send_email_async", fake_send)
    return sent


@pytest.fixture()
def client(session_factory, world, outbox):
    app = FastAPI()
    app.add_middleware(AuthenticationMiddleware, backend=SessionAuthBackend())
    app.add_middleware(SessionMiddleware, secret_key="test-secret")
    app.mount("/static", StaticFiles(directory=str(APP_DIR / "static")), name="static")
    app.include_router(admin_pubs.router, prefix="/admin/pubs")
    app.include_router(admin_leagues.router, prefix="/admin/leagues")
    app.include_router(quizmaster.router, prefix="/quizmaster")
    app.include_router(invitations.router, prefix="/invitations")
    app.include_router(invitations.accept_router, prefix="/invite")

    @app.get("/_test/login/{user_id}")
    async def _login(request: Request, user_id: int):
        request.session["user_id"] = user_id
        return {"ok": True}

    @app.get("/_test/whoami")
    async def _whoami(request: Request):
        return {"user_id": request.session.get("user_id")}

    @app.get("/_test/logout")
    async def _logout(request: Request):
        request.session.clear()
        return {"ok": True}

    def _get_db():
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = _get_db
    app.dependency_overrides[quizmaster.get_db] = _get_db
    return TestClient(app, follow_redirects=False)


def login(client, user_id):
    assert client.get(f"/_test/login/{user_id}").status_code == 200


def logout(client):
    client.get("/_test/logout")


def csrf(client, page_url):
    page = client.get(page_url)
    assert page.status_code == 200, page.text
    match = re.search(r'action="/invitations".*?name="csrf_token" value="([^"]+)"', page.text, re.S)
    assert match, "invitation form missing"
    return match.group(1), page


def venue_url(world, venue="Irish Rover"):
    return "/quizmaster/venue?" + urlencode({"league_id": world["league"], "venue": venue})


def send(client, page_url, **fields):
    token, _ = csrf(client, page_url)
    data = {"csrf_token": token, "return_to": page_url, **fields}
    return client.post("/invitations", data=data)


def token_from(outbox):
    match = re.search(r"/invite/([A-Za-z0-9_\-]+)", outbox[-1]["html"])
    assert match
    return match.group(1)


def test_admin_invites_publican_who_registers_in_one_step(client, db, world, outbox):
    login(client, world["admin"])
    page = f"/admin/pubs/{world['pub']}"
    response = send(client, page, email="Neil@Example.com ", role="pub_publican", pub_id=world["pub"])
    assert response.status_code == 303
    assert len(outbox) == 1 and outbox[0]["to"] == "neil@example.com"
    assert outbox[0]["subject"] == "Du bist eingeladen: Publican im Irish Rover"
    token = token_from(outbox)
    assert token in outbox[0]["text"]  # plain-text part carries the link, too
    stored = db.query(Invitation).one()
    assert stored.token_hash == inv.hash_token(token) and token not in stored.token_hash
    assert stored.expires_at - stored.created_at == timedelta(days=14)
    listing = client.get(page).text
    assert "neil@example.com" in listing and "Offene Einladungen" in listing

    logout(client)
    opened = client.get(f"/invite/{token}")
    assert opened.status_code == 200
    assert "Irish Rover" in opened.text and "neil@example.com" in opened.text
    assert opened.headers["referrer-policy"] == "no-referrer"
    done = client.post(f"/invite/{token}", data={"username": "neil", "password": PASSWORD,
                                                 "confirm_password": PASSWORD})
    assert done.status_code == 200, done.text
    assert "Willkommen an Bord" in done.text
    db.expire_all()
    neil = db.query(User).filter_by(username="neil").one()
    assert neil.email == "neil@example.com" and neil.is_verified and neil.hashed_password != PASSWORD
    assert db.query(PubPublican).filter_by(pub_id=world["pub"], user_id=neil.id).count() == 1
    assert db.query(Invitation).one().accepted_by == neil.id
    # logged in right away
    assert client.get(venue_url(world)).status_code == 200

    # valid once
    logout(client)
    assert client.get(f"/invite/{token}").status_code == 404
    again = client.post(f"/invite/{token}", data={"username": "neil2", "password": PASSWORD,
                                                  "confirm_password": PASSWORD})
    assert again.status_code == 404
    assert db.query(User).filter_by(username="neil2").count() == 0


def test_publican_invites_quizmaster_for_own_venue_only(client, db, world, outbox):
    login(client, world["ralf"])
    response = send(client, venue_url(world), email="padraig@example.com", role="quizmaster",
                    league_id=world["league"], venue="Irish Rover", can_merge_teams="1")
    assert response.status_code == 303
    assert outbox[-1]["subject"] == "Du bist eingeladen: Quizmaster im Irish Rover"
    invitation = db.query(Invitation).one()
    assert invitation.role == "quizmaster" and invitation.venue == "Irish Rover" and invitation.can_merge_teams

    token, _ = csrf(client, venue_url(world))
    base = {"csrf_token": token, "return_to": venue_url(world), "email": "martin@example.com"}
    # another venue, league-wide, or a publican: refused
    for extra in ({"role": "quizmaster", "league_id": world["league"], "venue": "Elsewhere"},
                  {"role": "quizmaster", "league_id": world["league"], "venue": ""},
                  {"role": "quizmaster", "league_id": world["second"], "venue": "Irish Rover"},
                  {"role": "venue_publican", "league_id": world["league"], "venue": "Irish Rover"},
                  {"role": "pub_publican", "pub_id": world["pub"]}):
        assert client.post("/invitations", data={**base, **extra}).status_code == 303
    assert db.query(Invitation).count() == 1
    assert len(outbox) == 1

    # publicans see no role selector, admins can pick publican as well
    _, page = csrf(client, venue_url(world))
    assert 'name="role" value="quizmaster"' in page.text and "<select name=\"role\"" not in page.text
    logout(client)
    login(client, world["admin"])
    _, page = csrf(client, venue_url(world))
    assert '<option value="venue_publican">' in page.text


def test_regular_user_cannot_invite_or_manage(client, db, world, outbox):
    login(client, world["admin"])
    send(client, venue_url(world), email="dirk@example.com", role="quizmaster", league_id=world["league"],
         venue="Irish Rover")
    invitation_id = db.query(Invitation.id).scalar()
    logout(client)
    login(client, world["other"])
    # no panel on pages they cannot open anyway; direct posts are refused
    client.get(venue_url(world))
    assert client.post("/invitations", data={"csrf_token": "x", "email": "a@example.com", "role": "quizmaster",
                                             "league_id": world["league"], "venue": "Irish Rover"}).status_code == 303
    assert client.post(f"/invitations/{invitation_id}/revoke", data={"csrf_token": "x"}).status_code == 303
    db.expire_all()
    assert db.query(Invitation).count() == 1
    assert db.get(Invitation, invitation_id).revoked_at is None
    assert len(outbox) == 1
    # anonymous: login redirect
    logout(client)
    assert client.post("/invitations", data={}).headers["location"] == "/auth/login"


def test_csrf_token_is_required(client, db, world, outbox):
    login(client, world["admin"])
    csrf(client, venue_url(world))
    response = client.post("/invitations", data={"csrf_token": "wrong", "email": "a@example.com",
                                                 "role": "quizmaster", "league_id": world["league"],
                                                 "venue": "Irish Rover", "return_to": venue_url(world)})
    assert response.status_code == 303
    assert db.query(Invitation).count() == 0 and not outbox


def test_resend_replaces_token_and_is_throttled(client, db, world, outbox):
    login(client, world["admin"])
    page = f"/admin/pubs/{world['pub']}"
    send(client, page, email="neil@example.com", role="pub_publican", pub_id=world["pub"])
    first = token_from(outbox)
    # the same address again right away: refused (no second mail)
    send(client, page, email="neil@example.com", role="pub_publican", pub_id=world["pub"])
    assert len(outbox) == 1
    invitation = db.query(Invitation).one()
    token, _ = csrf(client, page)
    assert client.post(f"/invitations/{invitation.id}/resend",
                       data={"csrf_token": token, "return_to": page}).status_code == 303
    assert len(outbox) == 1
    assert "gerade erst eine Einladung" in client.get(page).text

    # after the cool-down the resend works and the old link dies
    invitation.last_sent_at -= inv.RESEND_COOLDOWN + timedelta(seconds=1)
    db.commit()
    client.post(f"/invitations/{invitation.id}/resend", data={"csrf_token": token, "return_to": page})
    assert len(outbox) == 2
    second = token_from(outbox)
    assert second != first
    db.expire_all()
    assert db.query(Invitation).count() == 1 and db.query(Invitation).one().send_count == 2
    logout(client)
    assert client.get(f"/invite/{first}").status_code == 404
    assert client.get(f"/invite/{second}").status_code == 200


def test_new_invitation_to_open_address_renews_it(client, db, world, outbox):
    login(client, world["admin"])
    page = f"/admin/pubs/{world['pub']}"
    send(client, page, email="neil@example.com", role="pub_publican", pub_id=world["pub"])
    db.query(Invitation).one().last_sent_at -= timedelta(hours=1)
    db.commit()
    send(client, page, email="neil@example.com", role="pub_publican", pub_id=world["pub"])
    assert len(outbox) == 2
    assert db.query(Invitation).count() == 1


def test_daily_limit(client, db, world, outbox, monkeypatch):
    monkeypatch.setattr(inv, "MAX_SENDS_PER_DAY", 2)
    login(client, world["admin"])
    page = f"/admin/pubs/{world['pub']}"
    for name in ("a", "b", "c"):
        send(client, page, email=f"{name}@example.com", role="pub_publican", pub_id=world["pub"])
    assert len(outbox) == 2
    assert db.query(Invitation).count() == 2


def test_daily_limit_counts_resends(client, db, world, outbox, monkeypatch):
    monkeypatch.setattr(inv, "MAX_SENDS_PER_DAY", 3)
    login(client, world["admin"])
    page = f"/admin/pubs/{world['pub']}"
    send(client, page, email="a@example.com", role="pub_publican", pub_id=world["pub"])
    invitation = db.query(Invitation).one()
    token, _ = csrf(client, page)
    for _ in range(4):
        db.expire_all()
        invitation = db.query(Invitation).one()
        invitation.last_sent_at -= inv.RESEND_COOLDOWN + timedelta(seconds=1)  # past the cool-down
        db.commit()
        client.post(f"/invitations/{invitation.id}/resend", data={"csrf_token": token, "return_to": page})
    assert len(outbox) == 3  # 1 + 2 resends, then the cap
    assert "sehr viele Einladungen" in client.get(page).text
    # renewing via the send form counts, too
    db.expire_all()
    db.query(Invitation).one().last_sent_at -= timedelta(hours=1)
    db.commit()
    send(client, page, email="a@example.com", role="pub_publican", pub_id=world["pub"])
    assert len(outbox) == 3
    from app.models import InvitationSend
    assert db.query(InvitationSend).filter_by(inviter_id=world["admin"]).count() == 3
    # sends older than a day no longer count
    for row in db.query(InvitationSend).all():
        row.sent_at -= timedelta(days=1, seconds=1)
    db.commit()
    send(client, page, email="b@example.com", role="pub_publican", pub_id=world["pub"])
    assert len(outbox) == 4


def test_revoked_and_expired_links_are_invalid(client, db, world, outbox):
    login(client, world["admin"])
    page = f"/admin/pubs/{world['pub']}"
    send(client, page, email="neil@example.com", role="pub_publican", pub_id=world["pub"])
    neil_token = token_from(outbox)
    send(client, page, email="ralf2@example.com", role="pub_publican", pub_id=world["pub"])
    ralf_token = token_from(outbox)
    neil = db.query(Invitation).filter_by(email="neil@example.com").one()
    token, _ = csrf(client, page)
    assert client.post(f"/invitations/{neil.id}/revoke", data={"csrf_token": token, "return_to": page}).status_code == 303
    db.query(Invitation).filter_by(email="ralf2@example.com").one().expires_at = inv.now() - timedelta(seconds=1)
    db.commit()
    logout(client)
    for token in (neil_token, ralf_token, "not-a-token", "x" * 500):
        response = client.get(f"/invite/{token}")
        assert response.status_code == 404
        assert "ungültig, abgelaufen oder schon benutzt" in response.text
    response = client.post(f"/invite/{neil_token}", data={"username": "neil", "password": PASSWORD,
                                                          "confirm_password": PASSWORD})
    assert response.status_code == 404
    assert db.query(User).filter_by(username="neil").count() == 0


def _invite_other(client, world, outbox):
    login(client, world["ralf"])
    send(client, venue_url(world), email="OTHER@example.com", role="quizmaster", league_id=world["league"],
         venue="Irish Rover")
    token = token_from(outbox)
    logout(client)
    return token


def test_unverified_existing_account_is_taken_over_by_link_holder(client, db, world, outbox):
    """Somebody pre-registered other@example.com without proving it: the link holder owns it."""
    other = db.get(User, world["other"])
    other.verification_token = "pending-verify"
    other.reset_token = "pending-reset"
    other.oauth_provider, other.oauth_id = "github", "squatter"
    db.commit()
    token = _invite_other(client, world, outbox)
    users_before = db.query(User).count()

    # the submitted password is not ignored: it must pass the normal policy ...
    weak = client.post(f"/invite/{token}", data={"username": "otto", "password": "short", "confirm_password": "short"})
    assert weak.status_code == 400
    db.expire_all()
    assert db.query(LeagueQuizmaster).filter_by(user_id=world["other"]).count() == 0
    assert not db.get(User, world["other"]).is_verified

    # ... and becomes the account's password; old credentials are gone
    done = client.post(f"/invite/{token}", data={"username": "otto", "password": PASSWORD,
                                                 "confirm_password": PASSWORD})
    assert done.status_code == 200, done.text
    assert "Willkommen an Bord" in done.text
    db.expire_all()
    assert db.query(User).count() == users_before
    account = db.get(User, world["other"])
    from app.security import verify_password
    assert account.username == "otto" and verify_password(PASSWORD, account.hashed_password)
    assert account.is_verified
    assert account.verification_token is None and account.reset_token is None
    assert account.oauth_provider is None and account.oauth_id is None
    grant = db.query(LeagueQuizmaster).filter_by(user_id=world["other"]).one()
    assert grant.venue == "Irish Rover" and grant.created_by == world["ralf"]
    # logged in as the account right away
    assert client.get("/_test/whoami").json()["user_id"] == world["other"]


def test_verified_existing_account_needs_login(client, db, world, outbox):
    db.get(User, world["other"]).is_verified = True
    db.commit()
    hash_before = db.get(User, world["other"]).hashed_password
    token = _invite_other(client, world, outbox)
    response = client.post(f"/invite/{token}", data={"username": "otto", "password": PASSWORD,
                                                     "confirm_password": PASSWORD})
    assert response.status_code == 200
    assert "Es gibt schon ein Konto" in response.text
    assert 'href="/auth/login?next=/invite/continue"' in response.text
    assert token not in re.search(r'href="(/auth/login[^"]*)"', response.text).group(1)
    db.expire_all()
    assert db.query(LeagueQuizmaster).filter_by(user_id=world["other"]).count() == 0
    assert db.get(User, world["other"]).hashed_password == hash_before
    assert db.get(User, world["other"]).username == "other"
    assert db.query(Invitation).one().accepted_at is None
    assert client.get(venue_url(world)).status_code == 303  # not logged in

    # after logging in (the session keeps the invitation, not the URL) it can be accepted
    login(client, world["other"])
    page = client.get("/invite/continue")
    assert page.status_code == 200 and "Du bist als other angemeldet" in page.text
    assert client.post(f"/invite/{token}", data={}).status_code == 200
    db.expire_all()
    assert db.query(LeagueQuizmaster).filter_by(user_id=world["other"]).count() == 1
    # the pending invitation was used up
    assert client.get("/invite/continue").status_code == 404


def test_login_link_does_not_carry_the_token(client, db, world, outbox):
    token = _invite_other(client, world, outbox)
    page = client.get(f"/invite/{token}")
    login_links = set(re.findall(r'href="(/auth/login[^"]*)"', page.text))
    assert "/auth/login?next=/invite/continue" in login_links
    assert not any(token in link for link in login_links)
    # without a pending invitation in the session /invite/continue shows the generic page
    logout(client)
    assert client.get("/invite/continue").status_code == 404


def test_password_login_keeps_pending_invitation(session_factory, world, monkeypatch):
    from app.views import auth as auth_views

    assert auth_views.PENDING_INVITE_KEY == invitations.PENDING_INVITE_KEY
    db = session_factory()
    from app.security import get_password_hash
    user = db.get(User, world["other"])
    user.hashed_password = get_password_hash(PASSWORD)
    user.is_verified = True
    db.commit()
    db.close()
    app = FastAPI()
    app.add_middleware(SessionMiddleware, secret_key="test-secret")
    app.mount("/static", StaticFiles(directory=str(APP_DIR / "static")), name="static")
    app.include_router(auth_views.router, prefix="/auth")

    @app.get("/_test/pending")
    async def _pending(request: Request):
        request.session["pending_invite"] = "tok"
        request.session["junk"] = "x"
        return {}

    @app.get("/_test/session")
    async def _session(request: Request):
        return dict(request.session)

    def _get_db():
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = _get_db
    auth_views.login_ip_limiter.reset()
    auth_views.login_account_limiter.reset()
    test_client = TestClient(app, follow_redirects=False)
    test_client.get("/_test/pending")
    test_client.get("/auth/login?next=/invite/continue")
    response = test_client.post("/auth/login", data={"username": "other", "password": PASSWORD})
    assert response.status_code == 303 and response.headers["location"] == "/invite/continue"
    session = test_client.get("/_test/session").json()
    assert session.get("pending_invite") == "tok" and "junk" not in session


def test_signup_race_on_email_shows_invalid_link(client, db, world, outbox, monkeypatch):
    login(client, world["admin"])
    send(client, f"/admin/pubs/{world['pub']}", email="neil@example.com", role="pub_publican", pub_id=world["pub"])
    token = token_from(outbox)
    logout(client)
    from sqlalchemy.exc import IntegrityError

    original = inv.redeem

    def racing_redeem(session, invitation, user):
        # another request registered the address between our check and our insert
        # (one shared SQLite connection here, so: drop our insert, commit theirs, fail like the DB would)
        session.rollback()
        session.add(User(username="racer", email="neil@example.com", hashed_password="x", is_active=True))
        session.commit()
        raise IntegrityError("INSERT", {}, Exception("UNIQUE constraint failed: users.email"))

    monkeypatch.setattr(inv, "redeem", racing_redeem)
    response = client.post(f"/invite/{token}", data={"username": "neil", "password": PASSWORD,
                                                     "confirm_password": PASSWORD})
    monkeypatch.setattr(inv, "redeem", original)
    assert response.status_code == 404
    assert "Benutzername" not in response.text
    db.expire_all()
    assert db.query(User).filter_by(username="neil").count() == 0


def test_logged_in_user_accepts_for_own_account(client, db, world, outbox):
    login(client, world["admin"])
    page = f"/admin/leagues/{world['league']}"
    response = send(client, page, email="padraig@example.com", role="quizmaster", league_id=world["league"], venue="")
    assert response.status_code == 303
    assert outbox[-1]["subject"] == "Du bist eingeladen: Quizmaster in der Liga Rover League"
    token = token_from(outbox)
    logout(client)
    login(client, world["other"])
    page = client.get(f"/invite/{token}")
    assert "Du bist als other angemeldet" in page.text
    assert client.post(f"/invite/{token}", data={}).status_code == 200
    db.expire_all()
    grant = db.query(LeagueQuizmaster).filter_by(user_id=world["other"]).one()
    assert grant.venue is None  # every venue of the league
    assert not db.get(User, world["other"]).is_verified  # different address: nothing proven


def test_admin_invites_venue_publican_on_league_page(client, db, world, outbox):
    login(client, world["admin"])
    page = f"/admin/leagues/{world['second']}"
    send(client, page, email="host@example.com", role="venue_publican", league_id=world["second"], venue="")
    assert db.query(Invitation).count() == 0  # a publican needs a venue
    send(client, page, email="host@example.com", role="venue_publican", league_id=world["second"],
         venue="  The   Anchor ")
    token = token_from(outbox)
    logout(client)
    client.post(f"/invite/{token}", data={"username": "host", "password": PASSWORD, "confirm_password": PASSWORD})
    host = db.query(User).filter_by(username="host").one()
    assert db.query(VenuePublican).filter_by(user_id=host.id, league_id=world["second"], venue="The Anchor").count() == 1


def test_registration_rules_apply(client, db, world, outbox):
    login(client, world["admin"])
    send(client, f"/admin/pubs/{world['pub']}", email="neil@example.com", role="pub_publican", pub_id=world["pub"])
    token = token_from(outbox)
    logout(client)
    for data in ({"username": "neil", "password": "weak", "confirm_password": "weak"},
                 {"username": "neil", "password": PASSWORD, "confirm_password": PASSWORD + "x"},
                 {"username": "n", "password": PASSWORD, "confirm_password": PASSWORD},
                 {"username": "<b>neil</b>", "password": PASSWORD, "confirm_password": PASSWORD},
                 {"username": "Ralf", "password": PASSWORD, "confirm_password": PASSWORD}):
        response = client.post(f"/invite/{token}", data=data)
        assert response.status_code == 400, data
    db.expire_all()
    assert db.query(User).filter(User.email == "neil@example.com").count() == 0
    assert inv.is_pending(db.query(Invitation).one())


def test_inviter_who_lost_the_right_invalidates_link(client, db, world, outbox):
    login(client, world["ralf"])
    send(client, venue_url(world), email="martin@example.com", role="quizmaster", league_id=world["league"],
         venue="Irish Rover")
    token = token_from(outbox)
    db.query(PubPublican).filter_by(user_id=world["ralf"]).delete()
    db.commit()
    logout(client)
    assert client.get(f"/invite/{token}").status_code == 404


def test_redemption_is_single_use_across_sessions(session_factory, world):
    setup = session_factory()
    admin = setup.get(User, world["admin"])
    sent = inv.invite(setup, admin, "dirk@example.com", inv.ROLE_QUIZMASTER, league_id=world["league"],
                      venue="Irish Rover")
    setup.commit()
    token = sent.token
    setup.close()

    first, second = session_factory(), session_factory()
    a = inv.usable_invitation(first, token)
    b = inv.usable_invitation(second, token)
    assert a is not None and b is not None  # both requests looked it up before either redeemed
    assert inv.redeem(first, a, first.get(User, world["ralf"])) is True
    first.commit()
    assert inv.redeem(second, b, second.get(User, world["other"])) is None
    second.rollback()
    check = session_factory()
    assert check.query(LeagueQuizmaster).count() == 1
    assert check.query(LeagueQuizmaster).one().user_id == world["ralf"]
    for session in (first, second, check):
        session.close()


def test_publican_cannot_revoke_publican_invitations(client, db, world, outbox):
    login(client, world["admin"])
    send(client, venue_url(world), email="neil@example.com", role="venue_publican", league_id=world["league"],
         venue="Irish Rover")
    invitation = db.query(Invitation).one()
    logout(client)
    login(client, world["ralf"])
    token, page = csrf(client, venue_url(world))
    assert "neil@example.com" not in page.text  # not listed for publicans
    client.post(f"/invitations/{invitation.id}/revoke", data={"csrf_token": token})
    client.post(f"/invitations/{invitation.id}/resend", data={"csrf_token": token})
    db.expire_all()
    assert db.get(Invitation, invitation.id).revoked_at is None and len(outbox) == 1


def test_return_to_stays_on_known_pages(client, world):
    login(client, world["admin"])
    token, _ = csrf(client, venue_url(world))
    for target in ("https://evil.example/", "//evil.example", "/dashboard"):
        response = client.post("/invitations", data={"csrf_token": token, "return_to": target})
        assert response.headers["location"] == "/quizmaster/"


@pytest.mark.parametrize("league_wide", [False, True])
def test_invitation_mail_renders_in_both_languages(league_wide):
    context = {"invite_url": "https://x/invite/abc", "role": "Quizmaster", "place": "Irish Rover",
               "league_wide": league_wide, "inviter_name": "Ralf", "expires_on": "19.12.2026", "base_url": "https://x"}
    german = mail.render_mail("email/invitation.html", **context)
    english = mail.render_mail("email/invitation.html", "en", **context)
    assert "Einladung annehmen" in german and "Accept invitation" in english
    assert "https://x/invite/abc" in mail.html_to_plain_text(german)
    assert not re.search(r"\b(Sie|Ihr|Ihre|Ihnen)\b", mail.html_to_plain_text(german))
    hostile = mail.render_mail("email/invitation.html", **{**context, "place": "<script>x</script>"})
    assert "<script>x</script>" not in hostile


# --------------------------------------------------------------------------- #
# Link invitations (no e-mail address, shared via WhatsApp)
# --------------------------------------------------------------------------- #

def make_link(client, page_url, **fields):
    token, _ = csrf(client, page_url)
    return client.post("/invitations/link", data={"csrf_token": token, "return_to": page_url, **fields})


def link_token(response):
    match = re.search(r'id="invite-url"[^>]*value="[^"]*/invite/([A-Za-z0-9_\-]+)"', response.text)
    assert match, response.text
    return match.group(1)


def test_link_invitation_registers_new_account_without_known_address(client, db, world, outbox):
    login(client, world["ralf"])
    created = make_link(client, venue_url(world), label="Padraig", role="quizmaster",
                        league_id=world["league"], venue="Irish Rover", can_merge_teams="1", language="en")
    assert created.status_code == 200, created.text
    assert created.headers["cache-control"] == "no-store"
    token = link_token(created)
    assert "https://wa.me/?text=" in created.text
    assert "Hi Padraig!" in created.text and "Quizmaster at Irish Rover" in created.text  # message in English
    assert outbox == []  # nobody gets a mail
    stored = db.query(Invitation).one()
    assert stored.email is None and stored.label == "Padraig" and stored.can_merge_teams
    assert stored.token_hash == inv.hash_token(token)
    listing = client.get(venue_url(world)).text
    assert "Padraig" in listing and "Neuer Link" in listing

    logout(client)
    opened = client.get(f"/invite/{token}")
    assert opened.status_code == 200 and 'name="email"' in opened.text
    bad = client.post(f"/invite/{token}", data={"username": "padraig", "email": "nope", "password": PASSWORD,
                                                "confirm_password": PASSWORD})
    assert bad.status_code == 400
    done = client.post(f"/invite/{token}", data={"username": "padraig", "email": "Padraig@Example.com",
                                                 "password": PASSWORD, "confirm_password": PASSWORD})
    assert done.status_code == 200, done.text
    assert "padraig@example.com" in done.text  # asked to confirm the address
    db.expire_all()
    padraig = db.query(User).filter_by(username="padraig").one()
    assert padraig.email == "padraig@example.com"
    assert not padraig.is_verified and padraig.verification_token  # the link proves no address
    grant = db.query(LeagueQuizmaster).filter_by(user_id=padraig.id).one()
    assert grant.venue == "Irish Rover" and grant.can_merge_teams
    assert len(outbox) == 1 and outbox[0]["to"] == "padraig@example.com"  # verification mail
    assert client.get("/_test/whoami").json()["user_id"] == padraig.id

    logout(client)
    assert client.get(f"/invite/{token}").status_code == 404  # used once


def test_link_invitation_never_takes_over_an_existing_address(client, db, world, outbox):
    login(client, world["ralf"])
    token = link_token(make_link(client, venue_url(world), label="Someone", role="quizmaster",
                                 league_id=world["league"], venue="Irish Rover"))
    logout(client)
    # "other" exists but is not verified: still only after logging in to it
    response = client.post(f"/invite/{token}", data={"username": "taker", "email": "other@example.com",
                                                     "password": PASSWORD, "confirm_password": PASSWORD})
    assert response.status_code == 200
    assert "/auth/login?next=/invite/continue" in response.text
    db.expire_all()
    other = db.get(User, world["other"])
    assert other.hashed_password == "x" and other.username == "other"
    assert db.query(User).filter_by(username="taker").count() == 0
    assert db.query(Invitation).one().accepted_at is None


def test_link_invitation_for_logged_in_user_and_new_link(client, db, world, outbox):
    login(client, world["admin"])
    page = f"/admin/pubs/{world['pub']}"
    first = link_token(make_link(client, page, label="Neil", role="pub_publican", pub_id=world["pub"]))
    invitation = db.query(Invitation).one()
    token, _ = csrf(client, page)
    renewed = client.post(f"/invitations/{invitation.id}/resend", data={"csrf_token": token, "return_to": page})
    assert renewed.status_code == 200 and "Der alte funktioniert nicht mehr" in renewed.text
    second = link_token(renewed)
    assert second != first and outbox == []
    logout(client)
    assert client.get(f"/invite/{first}").status_code == 404

    login(client, world["other"])
    assert client.post(f"/invite/{second}").status_code == 200
    db.expire_all()
    assert db.query(PubPublican).filter_by(pub_id=world["pub"], user_id=world["other"]).count() == 1
    other = db.get(User, world["other"])
    assert not other.is_verified  # a link never verifies an address


def test_link_invitation_respects_who_may_invite(client, db, world):
    login(client, world["ralf"])
    for extra in ({"role": "quizmaster", "league_id": world["league"], "venue": "Elsewhere"},
                  {"role": "venue_publican", "league_id": world["league"], "venue": "Irish Rover"},
                  {"role": "pub_publican", "pub_id": world["pub"]},
                  {"role": "quizmaster", "league_id": world["league"], "venue": "Irish Rover", "label": "  "}):
        data = {"label": "X", **extra}
        assert make_link(client, venue_url(world), **data).status_code == 303
    assert db.query(Invitation).count() == 0
    logout(client)
    login(client, world["other"])
    assert client.post("/invitations/link", data={"label": "X", "role": "quizmaster",
                                                   "league_id": world["league"]}).status_code == 303
    assert db.query(Invitation).count() == 0
