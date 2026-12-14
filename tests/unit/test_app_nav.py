#!/usr/bin/env python3
"""Navigation of the installed app (standalone PWA has no browser back arrow).

Every page carries the app bar (Back, Reload) and the tab bar; CSS shows them
only in standalone mode. Back has a sensible fallback per page, quizmasters and
publicans get one extra tab, and browser requests that fail get an HTML error
page with the navigation instead of raw JSON.
"""
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from app import app_nav, main
from app.templates_config import templates

ROOT = Path(__file__).resolve().parents[2]
HTML = {"Accept": "text/html,application/xhtml+xml"}


def _context(path, user=None, staff=False, team_id=None, monkeypatch=None):
    scope = {"type": "http", "method": "GET", "path": path, "query_string": b"", "headers": [],
             "server": ("testserver", 80), "scheme": "http", "root_path": ""}
    request = Request(scope)
    if monkeypatch is not None:
        monkeypatch.setitem(templates.env.globals, "is_quizmaster", lambda user_id: staff)
        monkeypatch.setitem(templates.env.globals, "app_my_team_id", lambda user_id: team_id)
    return {"request": request, "user": user}


def _call(func, context):
    # pass_context helpers take a jinja Context; a plain dict with .get works for ours.
    return func.__wrapped__(context) if hasattr(func, "__wrapped__") else func(context)


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setitem(templates.env.globals, "is_quizmaster", lambda user_id: False)
    monkeypatch.setitem(templates.env.globals, "app_my_team_id", lambda user_id: None)
    return TestClient(main.app)


def test_every_page_carries_app_bar_tab_bar_and_script(client):
    body = client.get("/about").text
    assert "data-app-bar" in body and "data-tab-bar" in body and "data-app-back" in body
    assert "/static/js/app-nav.js" in body
    # Standalone mode is marked before the first paint (CSP nonce, no inline handler).
    assert "document.documentElement.classList.add('ll-standalone')" in body
    css = (ROOT / "app" / "static" / "css" / "styles.css").read_text(encoding="utf-8")
    assert ".ll-app-only { display: none; }" in css
    assert "@media (display-mode: standalone) { .ll-app-only { display: flex; } }" in css


def test_player_tabs_and_staff_tab(monkeypatch):
    user = SimpleNamespace(id=7, is_admin=False)
    tabs = _call(app_nav.app_tabs, _context("/teams/3", user, staff=False, team_id=3, monkeypatch=monkeypatch))
    assert [tab["key"] for tab in tabs] == ["start", "table", "scan", "team"]
    team = tabs[-1]
    assert team["href"] == "/teams/3" and team["active"]
    assert tabs[0]["href"] == "/dashboard/"

    staff = _call(app_nav.app_tabs, _context("/quizmaster/results/new", user, staff=True, monkeypatch=monkeypatch))
    assert [tab["key"] for tab in staff] == ["start", "table", "scan", "team", "staff"]
    assert staff[-1]["href"] == "/quizmaster/" and staff[-1]["active"]
    # No team yet: the tab leads to the team list.
    assert staff[3]["href"] == "/teams/"


def test_anonymous_start_tab_is_home(monkeypatch):
    tabs = _call(app_nav.app_tabs, _context("/", None, monkeypatch=monkeypatch))
    assert tabs[0]["href"] == "/" and tabs[0]["active"]
    assert [tab["key"] for tab in tabs] == ["start", "table", "scan", "team"]


@pytest.mark.parametrize("path, user, expected", [
    ("/leaderboard/nights/5", None, "/leaderboard/"),
    ("/leaderboard/nights/5/answers", None, "/leaderboard/nights/5"),
    ("/teams/4/join", None, "/teams/4"),
    ("/teams/4", None, "/teams/"),
    ("/leagues/rover/players", None, "/leagues/rover"),
    ("/leagues/rover", None, "/leaderboard/"),
    ("/quizmaster/pubs/1/social", "u", "/quizmaster/pubs"),
    ("/quizmaster/results/new", "u", "/quizmaster/"),
    ("/admin/team/3", "u", "/admin/team"),
    ("/admin/audit", "u", "/admin/"),
    ("/auth/change-password", "u", "/auth/profile"),
    ("/auth/profile", "u", "/dashboard/"),
    ("/auth/forgot-password", None, "/"),
    ("/contact", "u", "/dashboard/"),
])
def test_back_fallback_is_the_logical_parent(monkeypatch, path, user, expected):
    user = SimpleNamespace(id=1, is_admin=False) if user else None
    assert _call(app_nav.app_back_url, _context(path, user, monkeypatch=monkeypatch)) == expected


def test_tab_roots_hide_back(monkeypatch):
    user = SimpleNamespace(id=1, is_admin=False)
    assert _call(app_nav.app_is_tab_root, _context("/dashboard/", user, monkeypatch=monkeypatch))
    assert _call(app_nav.app_is_tab_root, _context("/dashboard/scan", user, monkeypatch=monkeypatch))
    assert not _call(app_nav.app_is_tab_root, _context("/leaderboard/nights/1", user, monkeypatch=monkeypatch))


@pytest.fixture()
def error_client(monkeypatch):
    from fastapi import FastAPI, HTTPException
    from starlette.exceptions import HTTPException as StarletteHTTPException
    from starlette.middleware.sessions import SessionMiddleware

    monkeypatch.setitem(templates.env.globals, "is_quizmaster", lambda user_id: False)
    monkeypatch.setitem(templates.env.globals, "app_my_team_id", lambda user_id: None)
    app = FastAPI()
    app.add_middleware(SessionMiddleware, secret_key="test-secret")
    app.add_exception_handler(StarletteHTTPException, main.html_http_exception_handler)
    from fastapi.staticfiles import StaticFiles
    app.mount("/static", StaticFiles(directory=str(ROOT / "app" / "static")), name="static")

    @app.get("/admin/secret")
    def admin_only():
        raise HTTPException(status_code=403, detail="Admin privileges required")

    @app.get("/api/v1/secret")
    def api_only():
        raise HTTPException(status_code=403, detail="Admin privileges required")

    return TestClient(app)


def test_browser_errors_are_html_pages_with_navigation(error_client):
    # Scripts and API clients (no text/html in Accept) keep the JSON answer ...
    response = error_client.get("/admin/secret")
    assert response.status_code == 403
    assert response.json() == {"detail": "Admin privileges required"}
    # ... a browser or the installed app gets a page with Back and the tab bar.
    response = error_client.get("/admin/secret", headers=HTML)
    assert response.status_code == 403
    assert response.headers["content-type"].startswith("text/html")
    assert "data-app-bar" in response.text and "data-tab-bar" in response.text
    assert "Kein Zugriff" in response.text


def test_api_paths_keep_json_errors(error_client):
    response = error_client.get("/api/v1/secret", headers=HTML)
    assert response.status_code == 403
    assert response.headers["content-type"].startswith("application/json")


def test_downloads_without_extension_are_marked():
    for name in ("set_detail.html", "dashboard.html"):
        source = (ROOT / "app" / "templates" / "qr" / name).read_text(encoding="utf-8")
        assert '/pdf" data-file' in source


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_app_nav_script_parses():
    subprocess.run(["node", "--check", str(ROOT / "app" / "static" / "js" / "app-nav.js")], check=True)
