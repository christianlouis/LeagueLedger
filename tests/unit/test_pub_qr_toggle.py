"""QR features can be switched off per pub (Pub.qr_enabled)."""
from types import SimpleNamespace

from starlette.requests import Request

from app import app_nav
from app.models import League, Pub
from app.templates_config import templates
from app.tenant import theme_from_pub
from app.views.checkin import qr_off


def _context(theme, monkeypatch):
    scope = {"type": "http", "method": "GET", "path": "/dashboard/", "query_string": b"", "headers": [],
             "server": ("testserver", 80), "scheme": "http", "root_path": ""}
    request = Request(scope)
    request.state.tenant = theme
    monkeypatch.setitem(templates.env.globals, "is_quizmaster", lambda user_id: False)
    monkeypatch.setitem(templates.env.globals, "app_my_team_id", lambda user_id: None)
    return {"request": request, "user": SimpleNamespace(id=1, is_admin=False)}


def _keys(context):
    return [tab["key"] for tab in app_nav.app_tabs(context)]


def test_scan_tab_follows_the_pub(monkeypatch):
    on = theme_from_pub(Pub(id=1, slug="a", name="A", qr_enabled=True))
    off = theme_from_pub(Pub(id=2, slug="b", name="B", qr_enabled=False))
    assert on.qr_enabled and not off.qr_enabled
    assert "scan" in _keys(_context(on, monkeypatch))
    assert "scan" not in _keys(_context(off, monkeypatch))
    assert "scan" in _keys(_context(None, monkeypatch))  # plain LeagueLedger keeps it


def test_checkin_blocked_only_when_the_pub_switched_off():
    assert qr_off(League(pub=Pub(qr_enabled=False)))
    assert not qr_off(League(pub=Pub(qr_enabled=True)))
    assert not qr_off(League())
    assert not qr_off(None)
