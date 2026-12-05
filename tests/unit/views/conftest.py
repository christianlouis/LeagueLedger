#!/usr/bin/env python3
"""Shared fixtures for view tests that need an HTTP client and an in-memory DB."""
from pathlib import Path

import pytest
from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.middleware.sessions import SessionMiddleware

from app.models import Base
from app.templates_config import templates
<<<<<<< HEAD
from app.views import leaderboard, leagues, quiz_results, quizmaster
from app.views.teams import routes as team_routes
=======
from app.views import calendar, leaderboard, public, quiz_results, quizmaster, schedule
>>>>>>> 2776840 (Plan quiz nights in advance and publish them as an ICS feed (#213))

APP_DIR = Path(__file__).resolve().parents[3] / "app"


@pytest.fixture()
def session_factory():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(bind=engine)
    return sessionmaker(autocommit=False, autoflush=False, bind=engine)


@pytest.fixture()
def db_session(session_factory):
    db = session_factory()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture()
def client(session_factory, monkeypatch):
    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    # The navbar helper opens its own (MySQL) session; keep tests offline.
    monkeypatch.setitem(templates.env.globals, "is_quizmaster", lambda user_id: False)

    app = FastAPI()
    app.add_middleware(SessionMiddleware, secret_key="test-secret")
    app.mount("/static", StaticFiles(directory=str(APP_DIR / "static")), name="static")
    app.include_router(quiz_results.router, prefix="/api")
    app.include_router(schedule.router, prefix="/quizmaster/schedule")
    app.include_router(quizmaster.router, prefix="/quizmaster")
    app.include_router(calendar.router, prefix="/leagues")
    app.include_router(public.api_router, prefix="/api/public")
    app.include_router(public.embed_router)
    app.include_router(leaderboard.router, prefix="/leaderboard")
<<<<<<< HEAD
    app.include_router(leagues.router, prefix="/leagues")
    app.include_router(team_routes.router, prefix="/teams")
    for module in (quiz_results, quizmaster, leaderboard, leagues, team_routes):
=======
    for module in (quiz_results, quizmaster, leaderboard, schedule, calendar, public):
>>>>>>> 2776840 (Plan quiz nights in advance and publish them as an ICS feed (#213))
        app.dependency_overrides[module.get_db] = override_get_db

    @app.get("/_test/login/{user_id}")
    async def _login(request: Request, user_id: int):
        request.session["user_id"] = user_id
        return {"ok": True}

    with TestClient(app) as test_client:
        yield test_client
