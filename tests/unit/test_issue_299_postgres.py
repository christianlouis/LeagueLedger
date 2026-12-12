"""#299 on a real PostgreSQL: deletes that SQLite lets through without checking foreign keys.

Skipped unless ``LL_TEST_POSTGRES_URL`` is set (CI job ``migrations-postgres``).
"""
import os
import re
from datetime import datetime
from pathlib import Path

import pytest
from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker
from starlette.middleware.authentication import AuthenticationMiddleware
from starlette.middleware.sessions import SessionMiddleware
from test_postgres import _fresh_database

from app import migrate
from app.auth import middleware as auth_middleware
from app.auth.middleware import SessionAuthBackend
from app.models import (
    Event,
    EventPlayer,
    EventResult,
    League,
    QRCode,
    QRRedemption,
    QRSet,
    Team,
    TeamAchievement,
    TeamAlias,
    User,
)
from app.templates_config import templates
from app.views import admin, admin_leagues, qr

APP_DIR = Path(__file__).resolve().parents[2] / "app"
PG_URL = os.environ.get("LL_TEST_POSTGRES_URL")

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(not PG_URL, reason="LL_TEST_POSTGRES_URL not set"),
]


@pytest.fixture()
def factory(monkeypatch):
    engine, drop = _fresh_database(PG_URL)
    migrate.migrate(engine)  # the real schema, with every foreign key
    session_factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    monkeypatch.setattr(auth_middleware, "SessionLocal", session_factory)
    yield session_factory
    drop()


@pytest.fixture()
def client(factory, monkeypatch):
    monkeypatch.setitem(templates.env.globals, "is_quizmaster", lambda user_id: False)
    app = FastAPI()
    app.add_middleware(AuthenticationMiddleware, backend=SessionAuthBackend())
    app.add_middleware(SessionMiddleware, secret_key="test-secret")
    app.mount("/static", StaticFiles(directory=str(APP_DIR / "static")), name="static")
    app.include_router(admin_leagues.router, prefix="/admin/leagues")
    app.include_router(admin.router, prefix="/admin")
    app.include_router(qr.router, prefix="/qr")

    @app.get("/_test/login/{user_id}")
    async def _login(request: Request, user_id: int):
        request.session["user_id"] = user_id
        return {"ok": True}

    def _get_db():
        session = factory()
        try:
            yield session
        finally:
            session.close()

    for dependency in (admin.get_db, admin_leagues.get_db, qr.get_db):
        app.dependency_overrides[dependency] = _get_db
    return TestClient(app)


@pytest.fixture()
def world(factory):
    db = factory()
    boss = User(username="boss", email="boss@example.com", hashed_password="x", is_admin=True, is_verified=True)
    player = User(username="player", email="player@example.com", hashed_password="x")
    league = db.query(League).first() or League(name="Irish Rover", slug="irish-rover", is_active=True)
    db.add_all([boss, player, league])
    db.commit()
    ids = {"boss": boss.id, "player": player.id, "league": league.id}
    db.close()
    return ids


def csrf(client):
    page = client.get("/admin/team")
    return re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)


def test_team_with_results_is_refused_and_deleted_once_it_has_none(client, factory, world):
    db = factory()
    team = Team(name="Quizzly Bears", league_id=world["league"])
    other = Team(name="Les Quizerables", league_id=world["league"])
    night = Event(league_id=world["league"], name="Quiz", event_date=datetime(2026, 12, 1, 20))
    db.add_all([team, other, night])
    db.commit()
    db.add_all([
        EventResult(event_id=night.id, team_id=team.id, points=10, rank=1),
        EventResult(event_id=night.id, team_id=other.id, points=8, rank=2),
        EventPlayer(event_id=night.id, team_id=team.id, name="Anna", name_key="anna"),
        TeamAlias(league_id=world["league"], team_id=team.id, name="Quizzly Bärs", name_key="quizzly bars"),
    ])
    db.commit()
    team_id, other_id = team.id, other.id
    db.close()

    client.get(f"/_test/login/{world['boss']}")
    response = client.post(f"/admin/team/{team_id}/delete", data={"csrf_token": csrf(client)}, follow_redirects=False)
    assert response.status_code == 409  # a clean refusal instead of a foreign key error
    db = factory()
    assert db.get(Team, team_id) is not None and db.query(EventPlayer).filter_by(team_id=team_id).count() == 1
    db.query(EventResult).filter_by(team_id=team_id).delete()
    db.commit()
    db.close()

    response = client.post(f"/admin/team/{team_id}/delete", data={"csrf_token": csrf(client)}, follow_redirects=False)
    assert response.status_code == 303

    db = factory()
    assert db.get(Team, team_id) is None
    assert db.query(EventResult).filter_by(team_id=team_id).count() == 0
    assert db.query(TeamAlias).filter_by(team_id=team_id).count() == 0
    assert db.query(EventResult).filter_by(team_id=other_id).count() == 1
    db.close()


def test_qr_set_delete_keeps_redeemed_codes_and_their_points(client, factory, world):
    db = factory()
    team = Team(name="Quizzly Bears", league_id=world["league"])
    qr_set = QRSet(name="Dezember", league_id=world["league"])
    db.add_all([team, qr_set])
    db.commit()
    unused = QRCode(code="unused", points=5, qr_set_id=qr_set.id, league_id=world["league"])
    redeemed = QRCode(code="redeemed", points=5, qr_set_id=qr_set.id, league_id=world["league"], use_count=1,
                      used=True)
    badge = QRCode(code="badge", points=0, qr_set_id=qr_set.id, league_id=world["league"],
                   achievement_name="Closest Guess", is_achievement_only=True)
    db.add_all([unused, redeemed, badge])
    db.commit()
    db.add_all([
        QRRedemption(qr_code_id=redeemed.id, code="redeemed", team_id=team.id, user_id=world["player"],
                     league_id=world["league"], points=5, source="qr"),
        # An achievement row alone (no redemption row) also keeps its code
        TeamAchievement(team_id=team.id, name="Closest Guess", qr_code_id=badge.id),
    ])
    db.commit()
    set_id, unused_id, redeemed_id, badge_id = qr_set.id, unused.id, redeemed.id, badge.id
    db.close()

    client.get(f"/_test/login/{world['boss']}")
    response = client.post(f"/qr/sets/{set_id}/delete", data={"csrf_token": csrf(client)}, follow_redirects=False)
    assert response.status_code == 303

    db = factory()
    assert db.get(QRSet, set_id) is None
    assert db.get(QRCode, unused_id) is None
    assert db.get(QRCode, redeemed_id).qr_set_id is None
    assert db.get(QRCode, badge_id).qr_set_id is None
    assert db.query(QRRedemption).filter_by(qr_code_id=redeemed_id).count() == 1
    assert db.query(TeamAchievement).filter_by(qr_code_id=badge_id).count() == 1
    db.close()
