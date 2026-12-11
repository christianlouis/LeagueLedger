#!/usr/bin/env python3
"""Multi-pub operation: admins create pubs, publicans get rights for their pub, pub groups behind a flag."""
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
from app.models import Base, Event, EventResult, League, Pub, PubGroup, PubGroupMember, PubPublican, Team, User
from app.pubs import group_standings, pub_publican_grants
from app.quiz_results import (
    can_edit_event,
    can_enter_results,
    can_merge_teams,
    is_quizmaster,
    quizmaster_scopes,
    visible_events_query,
)
from app.templates_config import templates
from app.views import admin_pubs

APP_DIR = Path(__file__).resolve().parents[3] / "app"


@pytest.fixture()
def session_factory(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    monkeypatch.setattr(auth_middleware, "SessionLocal", factory)
    monkeypatch.setitem(templates.env.globals, "is_quizmaster", lambda user_id: False)
    return factory


@pytest.fixture()
def db(session_factory):
    session = session_factory()
    yield session
    session.close()


@pytest.fixture()
def users(db):
    admin = User(username="admin", email="admin@example.com", hashed_password="x", is_admin=True, is_active=True)
    ralf = User(username="ralf", email="ralf@example.com", hashed_password="x", is_active=True)
    other = User(username="other", email="other@example.com", hashed_password="x", is_active=True)
    db.add_all([admin, ralf, other])
    db.commit()
    return {"admin": admin.id, "ralf": ralf.id, "other": other.id}


@pytest.fixture()
def client(session_factory, users):
    app = FastAPI()
    app.add_middleware(AuthenticationMiddleware, backend=SessionAuthBackend())
    app.add_middleware(SessionMiddleware, secret_key="test-secret")
    app.mount("/static", StaticFiles(directory=str(APP_DIR / "static")), name="static")
    app.include_router(admin_pubs.router, prefix="/admin/pubs")
    app.include_router(admin_pubs.groups_router, prefix="/admin/pub-groups")
    app.include_router(admin_pubs.public_router, prefix="/leaderboard")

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
    return TestClient(app, follow_redirects=False)


def login(client, user_id):
    assert client.get(f"/_test/login/{user_id}").status_code == 200


def token(client, url="/admin/pubs/new"):
    page = client.get(url)
    assert page.status_code == 200, page.text
    return re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)


def night(db, league, venue, results, day=14):
    event = Event(name="Quiz", league_id=league.id, location=venue, event_date=datetime(2027, 1, day, 19),
                  source="manual")
    db.add(event)
    db.flush()
    for rank, (team_name, points) in enumerate(results, start=1):
        team = db.query(Team).filter_by(league_id=league.id, name=team_name).first()
        if team is None:
            team = Team(name=team_name, league_id=league.id)
            db.add(team)
            db.flush()
        db.add(EventResult(event_id=event.id, team_id=team.id, points=points, rank=rank))
    db.commit()
    return event


# --- admin UI -----------------------------------------------------------------

def test_only_admins_manage_pubs(client, users):
    assert client.get("/admin/pubs").status_code == 401
    login(client, users["ralf"])
    assert client.get("/admin/pubs").status_code == 403
    assert client.post("/admin/pubs/new", data={"name": "Sneaky"}).status_code == 403


def test_admin_creates_pub_house_league_and_publican(client, users, session_factory):
    login(client, users["admin"])
    csrf = token(client)
    response = client.post("/admin/pubs/new", data={"name": "Irish  Rover", "city": "Hamburg", "is_active": "1",
                                                    "csrf_token": csrf})
    assert response.status_code == 303
    db = session_factory()
    pub = db.query(Pub).one()
    assert pub.name == "Irish Rover" and pub.slug == "irish-rover" and pub.is_active
    db.close()
    url = f"/admin/pubs/{pub.id}"
    assert client.post(f"{url}/house-league", data={"csrf_token": csrf}).status_code == 303
    assert client.post(f"{url}/publicans", data={"identifier": "RALF@example.com", "csrf_token": csrf}).status_code == 303
    # unknown account and duplicates are refused with a message, nothing is added
    client.post(f"{url}/publicans", data={"identifier": "nobody", "csrf_token": csrf})
    client.post(f"{url}/publicans", data={"identifier": "ralf", "csrf_token": csrf})
    db = session_factory()
    league = db.query(League).filter_by(pub_id=pub.id).one()
    assert league.slug == "irish-rover" and league.name == "Irish Rover"
    assert [link.user_id for link in db.query(PubPublican).all()] == [users["ralf"]]
    db.close()
    page = client.get(url)
    assert "ralf" in page.text and "Irish Rover" in page.text
    # a second house league with the same slug is refused
    client.post(f"{url}/house-league", data={"csrf_token": csrf})
    db = session_factory()
    assert db.query(League).count() == 1
    db.close()


def test_pub_form_validates_and_requires_csrf(client, users, session_factory):
    login(client, users["admin"])
    assert client.post("/admin/pubs/new", data={"name": "X Bar"}).status_code == 403
    csrf = token(client)
    assert client.post("/admin/pubs/new", data={"name": "A", "csrf_token": csrf}).status_code == 400
    assert client.post("/admin/pubs/new", data={"name": "Bad Site", "website": "javascript:alert(1)",
                                                "csrf_token": csrf}).status_code == 400
    client.post("/admin/pubs/new", data={"name": "Dup", "csrf_token": csrf})
    assert client.post("/admin/pubs/new", data={"name": "dup", "csrf_token": csrf}).status_code == 400


def test_link_and_unlink_existing_league(client, users, db, session_factory):
    rover = League(name="Irish Rover Quiz", slug="irish-rover-quiz", is_active=True)
    pub = Pub(name="Irish Rover", slug="irish-rover")
    db.add_all([rover, pub])
    db.commit()
    login(client, users["admin"])
    csrf = token(client)
    client.post(f"/admin/pubs/{pub.id}/leagues", data={"league_id": str(rover.id), "csrf_token": csrf})
    check = session_factory()
    assert check.get(League, rover.id).pub_id == pub.id
    check.close()
    client.post(f"/admin/pubs/{pub.id}/leagues/{rover.id}/unlink", data={"csrf_token": csrf})
    check = session_factory()
    assert check.get(League, rover.id).pub_id is None
    check.close()


# --- publican rights ----------------------------------------------------------

@pytest.fixture()
def rover(db, users):
    pub = Pub(name="Irish Rover", slug="irish-rover")
    db.add(pub)
    db.flush()
    league = League(name="Irish Rover", slug="irish-rover", is_active=True, pub_id=pub.id)
    elsewhere = League(name="Elsewhere", slug="elsewhere", is_active=True)
    db.add_all([league, elsewhere])
    db.add(PubPublican(pub_id=pub.id, user_id=users["ralf"]))
    db.commit()
    return {"pub": pub, "league": league, "elsewhere": elsewhere}


def test_pub_publican_gets_publican_rights_for_the_pubs_league(db, users, rover):
    ralf, other = db.get(User, users["ralf"]), db.get(User, users["other"])
    grants = pub_publican_grants(db, ralf)
    assert [(g.league_id, g.venue) for g in grants] == [(rover["league"].id, "Irish Rover")]
    assert is_quizmaster(db, ralf) and not is_quizmaster(db, other)
    assert can_enter_results(db, ralf, rover["league"].id, "irish rover")
    assert not can_enter_results(db, ralf, rover["league"].id, "Other Pub")
    assert not can_enter_results(db, ralf, rover["elsewhere"].id, "Irish Rover")
    assert can_merge_teams(db, ralf, rover["league"].id)
    scope = next(s for s in quizmaster_scopes(db, ralf) if s.league.id == rover["league"].id)
    assert scope.publican_venues == ["Irish Rover"]
    event = night(db, rover["league"], "Irish Rover", [("Bears", 30)])
    assert can_edit_event(db, ralf, event) and not can_edit_event(db, other, event)
    assert [e.id for e in visible_events_query(db, ralf).all()] == [event.id]


def test_inactive_pub_or_league_grants_nothing(db, users, rover):
    ralf = db.get(User, users["ralf"])
    rover["pub"].is_active = False
    db.commit()
    assert pub_publican_grants(db, ralf) == []
    rover["pub"].is_active = True
    rover["league"].is_active = False
    db.commit()
    assert pub_publican_grants(db, ralf) == []


# --- pub groups (feature flag) ------------------------------------------------

def test_pub_groups_are_off_by_default(client, users, monkeypatch, db):
    monkeypatch.delenv("PUB_GROUPS_ENABLED", raising=False)
    db.add(PubGroup(name="Hamburg Pubs", slug="hamburg", is_active=True))
    db.commit()
    login(client, users["admin"])
    assert client.get("/admin/pub-groups").status_code == 404
    assert client.get("/leaderboard/groups/hamburg").status_code == 404
    assert "Pub groups" not in client.get("/admin/pubs?lang=en").text


def test_group_table_combines_member_pubs(client, users, monkeypatch, db):
    monkeypatch.setenv("PUB_GROUPS_ENABLED", "true")
    rover_pub, sail_pub = Pub(name="Irish Rover", slug="rover"), Pub(name="Sail Inn", slug="sail")
    db.add_all([rover_pub, sail_pub])
    db.flush()
    rover = League(name="Rover", slug="rover-l", is_active=True, pub_id=rover_pub.id)
    sail = League(name="Sail", slug="sail-l", is_active=True, pub_id=sail_pub.id)
    db.add_all([rover, sail])
    db.commit()
    night(db, rover, "Irish Rover", [("Bears", 40), ("Owls", 30)])
    night(db, sail, "Sail Inn", [("Bears", 35), ("Sharks", 20)])
    group = PubGroup(name="Hamburg Pubs", slug="hamburg", is_active=True)
    db.add(group)
    db.flush()
    db.add_all([PubGroupMember(group_id=group.id, pub_id=rover_pub.id),
                PubGroupMember(group_id=group.id, pub_id=sail_pub.id)])
    db.commit()
    db.refresh(group)
    separate = group_standings(db, group)
    assert [(r["name"], r["pubs"], r["league_points"]) for r in separate][:2] == [
        ("Bears", ["Irish Rover"], 10), ("Bears", ["Sail Inn"], 10)]
    group.exchange_points = True
    db.commit()
    merged = group_standings(db, group)
    assert merged[0]["name"] == "Bears" and merged[0]["league_points"] == 20 and merged[0]["quiz_nights"] == 2
    assert sorted(merged[0]["pubs"]) == ["Irish Rover", "Sail Inn"] and merged[0]["rank"] == 1
    page = client.get("/leaderboard/groups/hamburg?year=2027")
    assert page.status_code == 200 and "Bears" in page.text and "Sail Inn" in page.text
    group.is_active = False
    db.commit()
    assert client.get("/leaderboard/groups/hamburg").status_code == 404


def test_admin_manages_groups_when_enabled(client, users, monkeypatch, db, session_factory):
    monkeypatch.setenv("PUB_GROUPS_ENABLED", "1")
    pub = Pub(name="Irish Rover", slug="rover")
    db.add(pub)
    db.commit()
    login(client, users["admin"])
    csrf = token(client, "/admin/pub-groups/new")
    assert client.post("/admin/pub-groups/new", data={"name": "Hamburg Pubs", "csrf_token": csrf}).status_code == 303
    check = session_factory()
    group = check.query(PubGroup).one()
    assert group.slug == "hamburg-pubs" and not group.is_active  # off until switched on
    check.close()
    client.post(f"/admin/pub-groups/{group.id}/members", data={"pub_id": str(pub.id), "csrf_token": csrf})
    client.post(f"/admin/pub-groups/{group.id}/league", data={"csrf_token": csrf})
    check = session_factory()
    assert check.query(PubGroupMember).count() == 1
    assert check.query(League).filter_by(pub_group_id=group.id).one().slug == "group-hamburg-pubs"
    check.close()
    client.post(f"/admin/pub-groups/{group.id}/members/{pub.id}/delete", data={"csrf_token": csrf})
    check = session_factory()
    assert check.query(PubGroupMember).count() == 0
    check.close()


def test_review_fixes_ambiguous_publican_rename_lock_and_long_slug(client, users, db, session_factory):
    """Copilot findings: never guess the publican, keep the venue name while linked, cap generated slugs."""
    # "ralf@example.com" is also someone else's username.
    db.add(User(username="ralf@example.com", email="x@example.com", hashed_password="x", is_active=True))
    pub = Pub(name="Irish Rover", slug="rover")
    db.add(pub)
    db.commit()
    login(client, users["admin"])
    csrf = token(client, f"/admin/pubs/{pub.id}")
    client.post(f"/admin/pubs/{pub.id}/publicans", data={"identifier": "ralf@example.com", "csrf_token": csrf})
    check = session_factory()
    assert check.query(PubPublican).count() == 0
    check.close()

    db.add(League(name="Rover", slug="rover-l", is_active=True, pub_id=pub.id))
    db.commit()
    response = client.post(f"/admin/pubs/{pub.id}?lang=en", data={"name": "Rover Bar", "slug": "rover", "csrf_token": csrf})
    assert response.status_code == 400 and "before renaming it" in response.text
    response = client.post(f"/admin/pubs/{pub.id}", data={"name": "Rover Bar", "slug": "rover", "csrf_token": csrf})
    assert response.status_code == 400 and "bevor du ihn umbenennst" in response.text  # German by default (#216)
    check = session_factory()
    assert check.get(Pub, pub.id).name == "Irish Rover"
    check.close()

    long_name = "Pub " + "a" * 190
    assert client.post("/admin/pubs/new", data={"name": long_name, "csrf_token": csrf}).status_code == 303
    check = session_factory()
    assert len(check.query(Pub).filter(Pub.name == long_name).one().slug) <= 120
    check.close()


def test_group_table_keeps_past_seasons_and_group_leagues_stay_private(client, users, monkeypatch, db):
    from datetime import date

    from app.league_context import get_active_leagues
    from app.models import Season

    monkeypatch.setenv("PUB_GROUPS_ENABLED", "1")
    rover_pub = Pub(name="Irish Rover", slug="rover")
    db.add(rover_pub)
    db.flush()
    rover = League(name="Rover", slug="rover-l", is_active=True, pub_id=rover_pub.id)
    group = PubGroup(name="Hamburg Pubs", slug="hamburg", is_active=True)
    db.add_all([rover, group])
    db.flush()
    db.add(PubGroupMember(group_id=group.id, pub_id=rover_pub.id))
    group_league = League(name="Hamburg Pubs", slug="group-hamburg", is_active=True, pub_group_id=group.id)
    db.add(group_league)
    db.flush()
    past = Season(league_id=group_league.id, name="Season 25/26", start_date=date(2025, 9, 1),
                  end_date=date(2026, 8, 31))
    db.add(past)
    db.commit()
    night(db, rover, "Irish Rover", [("Bears", 40), ("Owls", 30)])
    page = client.get(f"/leaderboard/groups/hamburg?season={past.id}")
    assert page.status_code == 200 and "Season 25/26" in page.text and "01.09.2025" in page.text
    page = client.get("/leaderboard/groups/hamburg?year=2025")
    assert "Season 25/26" in page.text
    assert all(league.pub_group_id is None for league in get_active_leagues(db))


def test_admin_links_and_unlinks_a_subscription(client, users, session_factory):
    db = session_factory()
    crown = Pub(name="The Crown", slug="crown")
    other = Pub(name="Other", slug="other", subscription_ref="kdq-taken-000000000000000000")
    db.add_all([crown, other])
    db.commit()
    login(client, users["admin"])
    csrf = token(client, f"/admin/pubs/{crown.id}")
    url = f"/admin/pubs/{crown.id}/subscription"
    assert client.post(url, data={"subscription_ref": "kdq-taken-000000000000000000", "csrf_token": csrf}).status_code == 303
    db.expire_all()
    assert db.get(Pub, crown.id).subscription_ref is None  # already belongs to another pub
    assert client.post(url, data={"subscription_ref": "bad ref!", "csrf_token": csrf}).status_code == 303
    db.expire_all()
    assert db.get(Pub, crown.id).subscription_ref is None
    client.post(url, data={"subscription_ref": "kdq-0123456789abcdef01234567", "plan_status": "frozen",
                           "csrf_token": csrf})
    db.expire_all()
    pub = db.get(Pub, crown.id)
    assert (pub.subscription_ref, pub.plan, pub.plan_status) == ("kdq-0123456789abcdef01234567", "subscription", "frozen")
    assert "kdq-0123456789abcdef01234567" in client.get(f"/admin/pubs/{crown.id}").text
    client.post(url, data={"subscription_ref": "", "csrf_token": csrf})
    db.expire_all()
    pub = db.get(Pub, crown.id)
    assert (pub.subscription_ref, pub.plan, pub.plan_status) == (None, None, "active")
    login(client, users["ralf"])
    assert client.post(url, data={"subscription_ref": "kdq-0123456789abcdef01234567", "csrf_token": csrf}).status_code == 403
    db.close()
