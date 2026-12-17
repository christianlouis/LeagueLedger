"""Hourly sign-up mail to the operator."""
from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import signup_alert
from app.models import Base, Invitation, League, Pub, Team, User

NOW = datetime(2027, 1, 7, 22, 5)  # UTC; window 21:00-22:00
IN = datetime(2027, 1, 7, 21, 30)
BEFORE = datetime(2027, 1, 7, 20, 59)


@pytest.fixture()
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()
    engine.dispose()


def _setup(db):
    rover = Pub(name="Irish Rover", slug="irish-rover")
    demo = Pub(name="Demo Pub", slug="demo-x", is_demo=True)
    db.add_all([rover, demo])
    db.flush()
    league = League(name="Irish Rover", slug="irish-rover", pub_id=rover.id)
    demo_league = League(name="Demo", slug="demo-x", pub_id=demo.id)
    db.add_all([league, demo_league])
    db.flush()
    old = User(username="old", email="old@example.com", created_at=BEFORE)
    padraic = User(username="padraic", email="p@example.com", created_at=IN, is_verified=True,
                   oauth_provider="google")
    db.add_all([old, padraic])
    db.flush()
    db.add(Invitation(role="quizmaster", league_id=league.id, venue="Irish Rover", token_hash="a" * 64,
                      label="Padraic", expires_at=NOW + timedelta(days=9), accepted_at=IN,
                      accepted_by=padraic.id))
    db.add(Invitation(role="pub_publican", pub_id=rover.id, token_hash="b" * 64, label="Neil",
                      expires_at=NOW + timedelta(days=9)))
    db.add_all([Team(name="Quizzly Bears", league_id=league.id, owner_id=padraic.id, created_at=IN),
                Team(name="Demo Team", league_id=demo_league.id, created_at=IN),
                Team(name="Old Team", league_id=league.id, created_at=BEFORE)])
    db.commit()


def test_window_is_previous_full_hour():
    assert signup_alert.window(NOW) == (datetime(2027, 1, 7, 21), datetime(2027, 1, 7, 22))


def test_collects_only_new_real_signups(db):
    _setup(db)
    digest = signup_alert.collect(db, *signup_alert.window(NOW))
    assert digest.invitations == ["Padraic: angenommen von padraic als Quizmaster, Irish Rover"]
    assert digest.users == ["padraic, über Google"]
    assert digest.teams == ["Quizzly Bears (Irish Rover), angelegt von padraic"]


def test_sends_once_with_content(db, monkeypatch):
    _setup(db)
    monkeypatch.setenv("SIGNUP_ALERT_TO", "ops@example.com")
    sent = []
    signup_alert.run(db, now=NOW, send=lambda to, subject, body, plain: sent.append((to, subject, plain)) or True)
    assert len(sent) == 1
    to, subject, plain = sent[0]
    assert to == "ops@example.com"
    assert "1 Einladung(en) angenommen" in subject
    assert "Quizzly Bears" in plain and "Demo Team" not in plain and "@" not in plain


def test_quiet_hour_sends_nothing(db, monkeypatch):
    _setup(db)
    monkeypatch.setenv("SIGNUP_ALERT_TO", "ops@example.com")
    sent = []
    signup_alert.run(db, now=NOW + timedelta(hours=3), send=lambda *a: sent.append(a) or True)
    assert sent == []
