#!/usr/bin/env python3
"""Small consistency fixes from issue #299 (base URL, limits, defaults, tooling)."""
import importlib
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import base_url, security_config
from app.models import Base, League, QRCode, QRRedemption, Team, User
from app.quiz_results import MAX_PLACEMENT_ENTRIES, parse_placement_points
from app.redemptions import redeem, team_points
from app.views.admin_leagues import MAX_SCHEME_ENTRIES, parse_points_scheme

ROOT = Path(__file__).resolve().parents[2]


class _Request:
    base_url = "http://quiz.local:8000/"


# --- LEAGUELEDGER_BASE_URL: one rule everywhere ------------------------------

def test_base_url_prefers_configuration_then_request_then_dev(monkeypatch):
    monkeypatch.delenv("LEAGUELEDGER_BASE_URL", raising=False)
    monkeypatch.delenv("APP_BASE_URL", raising=False)
    assert base_url.configured_base_url() == ""
    assert base_url.public_base_url(_Request()) == "http://quiz.local:8000"
    assert base_url.public_base_url() == "http://localhost:8000"
    monkeypatch.setenv("APP_BASE_URL", "https://old-name.example/")
    assert base_url.public_base_url(_Request()) == "https://old-name.example"
    monkeypatch.setenv("LEAGUELEDGER_BASE_URL", " https://quiz.example.org/ ")
    assert base_url.public_base_url(_Request()) == "https://quiz.example.org"
    assert base_url.public_base_url() == "https://quiz.example.org"


def test_no_module_falls_back_to_a_foreign_host():
    offenders = [
        path.relative_to(ROOT).as_posix()
        for path in sorted((ROOT / "app").rglob("*.py"))
        if "rover.leagueledger.net" in path.read_text(encoding="utf-8")
    ]
    assert offenders == []


def test_unconfigured_installation_trusts_no_foreign_origin_and_keeps_secure_cookies(monkeypatch):
    for name in ("LEAGUELEDGER_BASE_URL", "APP_BASE_URL", "CORS_ALLOWED_ORIGINS", "SESSION_COOKIE_SECURE"):
        monkeypatch.delenv(name, raising=False)
    assert security_config.get_base_url() == "http://localhost:8000"
    assert security_config.get_allowed_origins() == ["http://localhost:8000"]
    assert security_config.session_cookie_secure() is True
    monkeypatch.setenv("LEAGUELEDGER_BASE_URL", "http://quiz.lan:8000")
    assert security_config.session_cookie_secure() is False
    monkeypatch.setenv("LEAGUELEDGER_BASE_URL", "https://quiz.example.org")
    assert security_config.session_cookie_secure() is True
    assert security_config.get_allowed_origins() == ["https://quiz.example.org"]


def test_mail_links_and_sender_defaults(monkeypatch):
    from app.utils import mail

    for name in ("LEAGUELEDGER_BASE_URL", "APP_BASE_URL", "MAIL_FROM"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(mail, "load_dotenv", lambda *args, **kwargs: False, raising=False)
    try:
        reloaded = importlib.reload(mail)
        assert reloaded.MAIL_FROM == "noreply@leagueledger.net"
        assert reloaded.APP_BASE_URL == "http://localhost:8000"
    finally:
        monkeypatch.undo()
        importlib.reload(mail)
    template = (ROOT / ".env.template").read_text(encoding="utf-8")
    assert "MAIL_FROM=noreply@leagueledger.net" in template


# --- Points scheme: forms and engine share one limit ---------------------------

def test_points_scheme_form_accepts_what_the_engine_accepts():
    assert MAX_SCHEME_ENTRIES == MAX_PLACEMENT_ENTRIES
    longest = ", ".join(str(n) for n in range(MAX_PLACEMENT_ENTRIES, 0, -1))
    table, error = parse_points_scheme(longest)
    assert error is None and len(table) == MAX_PLACEMENT_ENTRIES
    assert parse_placement_points(table) == [float(n) for n in table]
    assert parse_points_scheme(longest + ", 0") == (None, "too_many")
    with pytest.raises(ValueError):
        parse_placement_points(list(table) + [0])


# --- Achievement-only codes book no points -------------------------------------

@pytest.fixture()
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(autocommit=False, autoflush=False, bind=engine)()
    try:
        yield session
    finally:
        session.close()


def test_redeeming_an_achievement_only_code_books_zero_points(db):
    league = League(name="Irish Rover", slug="irish-rover", is_active=True)
    user = User(username="anna", email="anna@example.com", hashed_password="x")
    db.add_all([league, user])
    db.commit()
    team = Team(name="Quizzly Bears", league_id=league.id)
    # A row from before the fix: flag set, points still on the code
    badge = QRCode(code="badge", points=25, is_achievement_only=True, league_id=league.id)
    bonus = QRCode(code="bonus", points=5, league_id=league.id)
    db.add_all([team, badge, bonus])
    db.commit()

    record = redeem(db, badge, user_id=user.id, team_id=team.id, league_id=league.id, now=datetime(2026, 12, 12, 21))
    db.commit()
    assert record.points == 0
    assert team_points(db, team.id) == 0
    redeem(db, bonus, user_id=user.id, team_id=team.id, league_id=league.id, now=datetime(2026, 12, 12, 21, 5))
    db.commit()
    assert team_points(db, team.id) == 5
    assert db.query(QRRedemption).count() == 2


# --- Winner card comment and translation tooling --------------------------------

def test_move_night_comment_matches_the_card_validity():
    from app.winner_cards import CARD_VALID_DAYS

    source = (ROOT / "app" / "schedule.py").read_text(encoding="utf-8")
    assert CARD_VALID_DAYS == 7
    assert "14 days" not in source


def test_translation_script_finds_its_babel_config(tmp_path):
    config = ROOT / "babel.cfg"
    assert config.is_file()
    script = (ROOT / "scripts" / "compile_translations.py").read_text(encoding="utf-8")
    assert "babel.cfg" in script and "open(babel_cfg" not in script  # no config written at run time
    pot = tmp_path / "messages.pot"
    done = subprocess.run(
        [sys.executable, "-m", "babel.messages.frontend", "extract", "-F", str(config), "-o", str(pot), "."],
        cwd=ROOT, capture_output=True, text=True,
    )
    assert done.returncode == 0, done.stderr
    catalog = pot.read_text(encoding="utf-8")
    assert 'msgid "Delete Set"' in catalog  # a template string
    assert "app/templates/" in catalog
