#!/usr/bin/env python3
from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

from app.db_migrations import add_event_result_columns
from app.models import Base, Event, EventResult, League, LeagueQuizmaster, QRCode, Team, User
from app.quiz_results import (
    ResultRow,
    ResultValidationError,
    assign_ranks,
    can_enter_results,
    compute_signature,
    league_standings,
    quizmaster_scopes,
    verify_signature,
)


@pytest.fixture()
def db_session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    db = sessionmaker(bind=engine)()
    try:
        yield db
    finally:
        db.close()


def test_assign_ranks_uses_competition_ranking():
    rows = assign_ranks([ResultRow("A", 10), ResultRow("B", 10), ResultRow("C", 5)])
    assert [r.rank for r in rows] == [1, 1, 3]


def test_explicit_ranks_are_kept():
    rows = assign_ranks([ResultRow("A", 10, rank=2), ResultRow("B", 12, rank=1)])
    assert [r.rank for r in rows] == [2, 1]


def test_signature_roundtrip():
    body = b'{"a":1}'
    sig = compute_signature("k", "100", body)
    assert verify_signature(["k"], "100", sig, body, now=100) is None
    assert verify_signature(["k"], "100", sig, body + b" ", now=100) == "invalid_signature"
    assert verify_signature(["k"], "100", sig, body, now=1000) == "stale_timestamp"
    assert verify_signature(["k"], "abc", sig, body, now=100) == "invalid_timestamp"


def _night(db, league, venue, qm_name, results, days_ago=1, source="manual"):
    event = Event(name="Quiz", league_id=league.id, location=venue, quizmaster_name=qm_name,
                  event_date=datetime.now() - timedelta(days=days_ago), source=source)
    db.add(event)
    db.flush()
    for team, points in results:
        db.add(EventResult(event_id=event.id, team_id=team.id, points=points, source=source))
    db.commit()
    return event


def test_venue_league_combines_quizmasters_and_qr_points(db_session):
    rover = League(name="Irish Rover", slug="irish-rover", is_active=True)
    db_session.add(rover)
    db_session.commit()
    bears, newton, idle = (Team(name=n, league_id=rover.id) for n in ("Bears", "Newton", "Idle"))
    db_session.add_all([bears, newton, idle])
    db_session.commit()

    _night(db_session, rover, "Irish Rover", "Christian", [(bears, 10), (newton, 8)], source="quizarium")
    _night(db_session, rover, "Irish Rover", "Anna", [(newton, 10), (bears, 6)])
    _night(db_session, rover, "Kneipe Nord", "Ben", [(newton, 5)], days_ago=40)
    db_session.add(QRCode(code="qr1", points=2, redeemed_at_team=bears.id, used=True,
                          redeemed_at=datetime.now(), league_id=rover.id))
    db_session.commit()

    overall = league_standings(db_session, rover.id)
    assert [(t["name"], t["points"], t["rank"]) for t in overall] == [
        ("Newton", 23, 1), ("Bears", 18, 2), ("Idle", 0, 3)
    ]
    assert overall[0]["quiz_nights"] == 3

    at_rover = league_standings(db_session, rover.id, venue="irish rover")
    assert [(t["name"], t["points"]) for t in at_rover] == [("Newton", 18), ("Bears", 16)]

    month = league_standings(db_session, rover.id, cutoff=datetime.now() - timedelta(days=30))
    assert month[0]["name"] == "Bears" and month[0]["points"] == 18


def test_no_cross_league_leakage(db_session):
    a = League(name="A", slug="a", is_active=True)
    b = League(name="B", slug="b", is_active=True)
    db_session.add_all([a, b])
    db_session.commit()
    team_a, team_b = Team(name="TA", league_id=a.id), Team(name="TB", league_id=b.id)
    db_session.add_all([team_a, team_b])
    db_session.commit()
    _night(db_session, b, "X", "Q", [(team_b, 99)])

    assert [t["name"] for t in league_standings(db_session, a.id)] == ["TA"]


def test_quizmaster_scopes(db_session):
    league = League(name="Rover", slug="rover", is_active=True)
    admin = User(username="admin", email="a@x", is_admin=True)
    qm = User(username="qm", email="q@x")
    wide = User(username="wide", email="w@x")
    db_session.add_all([league, admin, qm, wide])
    db_session.commit()
    db_session.add_all([
        LeagueQuizmaster(league_id=league.id, user_id=qm.id, venue="Irish Rover"),
        LeagueQuizmaster(league_id=league.id, user_id=wide.id, venue=None),
    ])
    db_session.commit()

    assert can_enter_results(db_session, admin, league.id, "anywhere")
    assert can_enter_results(db_session, qm, league.id, " irish  rover ")
    assert not can_enter_results(db_session, qm, league.id, "Elsewhere")
    assert can_enter_results(db_session, wide, league.id, "Elsewhere")
    assert quizmaster_scopes(db_session, qm)[0].venues == ["Irish Rover"]


def test_migration_adds_event_columns_on_legacy_schema():
    engine = create_engine("sqlite:///:memory:")
    with engine.connect() as conn:
        conn.execute(text("CREATE TABLE events (id INTEGER PRIMARY KEY, name VARCHAR(100), event_date DATETIME)"))
        conn.commit()
        add_event_result_columns(conn, bind=engine)
        add_event_result_columns(conn, bind=engine)  # idempotent
        columns = {c["name"] for c in inspect(engine).get_columns("events")}
        indexes = {i["name"] for i in inspect(engine).get_indexes("events")}
    assert {"source", "external_id", "payload_hash", "quizmaster_id", "quizmaster_name"} <= columns
    assert "_event_source_external_uc" in indexes
