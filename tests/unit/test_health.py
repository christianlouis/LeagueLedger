#!/usr/bin/env python3
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from app import db as db_module
from app.views import health


def make_client():
    app = FastAPI()
    app.include_router(health.router)
    return TestClient(app)


def test_livez_needs_no_database():
    response = make_client().get("/livez")
    assert response.status_code == 200 and response.json() == {"status": "ok"}
    assert response.headers["cache-control"] == "no-store"


def test_healthz_is_503_until_startup_finished(monkeypatch):
    monkeypatch.setitem(health._state, "ready", False)
    assert make_client().get("/healthz").status_code == 503


def test_healthz_checks_the_database(monkeypatch):
    monkeypatch.setitem(health._state, "ready", True)
    monkeypatch.setattr(db_module, "engine", create_engine("sqlite://"))
    assert make_client().get("/healthz").json() == {"status": "ok"}
    monkeypatch.setattr(db_module, "engine", create_engine("sqlite:////nonexistent/dir/x.db"))
    response = make_client().get("/healthz")
    assert response.status_code == 503 and response.json() == {"status": "database_unavailable"}
