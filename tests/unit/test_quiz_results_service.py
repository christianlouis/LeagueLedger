#!/usr/bin/env python3
from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

from app.db_migrations import add_event_result_columns, add_league_scoring_columns
from app.models import Base, Event, EventResult, League, LeagueQuizmaster, QRCode, QRRedemption, Team, User
from app.quiz_results import (
    DEFAULT_PLACEMENT_POINTS,
    ResultRow,
    assign_ranks,
    can_enter_results,
    competition_ranks,
    compute_signature,
    league_standings,
    night_ranks,
    parse_placement_points,
    placement_table,
    points_for_placement,
    quizmaster_scopes,
    verify_signature,
)


def _add_redeemed_qr(db, qr_code):
    """Add a redeemed QR code together with its redemption audit row."""
    db.add(qr_code)
    db.flush()
    db.add(QRRedemption(qr_code_id=qr_code.id, code=qr_code.code, team_id=qr_code.redeemed_at_team,
                        points=qr_code.points, redeemed_at=qr_code.redeemed_at))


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


def test_sent_ranks_are_replaced_by_placement_from_points():
    rows = assign_ranks([ResultRow("A", 10, rank=1), ResultRow("B", 12, rank=2), ResultRow("C", 12, rank=3)])
    assert [r.rank for r in rows] == [3, 1, 1]


def test_competition_ranking_skips_after_ties():
    assert competition_ranks([50, 40, 40, 30, 30, 30, 10]) == [1, 2, 2, 4, 4, 4, 7]
    assert competition_ranks([]) == []


def test_default_placement_table():
    table = placement_table(None)
    assert table == DEFAULT_PLACEMENT_POINTS == [10, 8, 6, 5, 4, 3, 2, 1]
    assert [points_for_placement(table, p) for p in range(1, 11)] == [10, 8, 6, 5, 4, 3, 2, 1, 1, 1]


def test_parse_placement_points_accepts_admin_text_and_rejects_bad_tables():
    assert parse_placement_points("[12, 9, 7]") == [12, 9, 7]
    assert parse_placement_points("5, 3, 1.5") == [5, 3, 1.5]
    assert parse_placement_points([3, 2, 0]) == [3, 2, 0]
    for bad in ([], "[]", [1, 2], [3, -1], ["x"], [True], "nonsense"):
        with pytest.raises((ValueError, TypeError)):
            parse_placement_points(bad)


def test_invalid_stored_table_falls_back_to_default():
    assert placement_table(League(name="X", slug="x", placement_points=[1, 5])) == DEFAULT_PLACEMENT_POINTS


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


def _league(db, slug="rover", **kwargs):
    league = League(name=slug.title(), slug=slug, is_active=True, **kwargs)
    db.add(league)
    db.commit()
    return league


def _teams(db, league, *names):
    teams = [Team(name=n, league_id=league.id) for n in names]
    db.add_all(teams)
    db.commit()
    return teams


def _table(standings, *fields):
    return [tuple(t[f] for f in ("name",) + fields) for t in standings]


def test_venue_league_awards_placement_points_across_quizmasters(db_session):
    rover = _league(db_session, "irish-rover")
    bears, newton, idle = _teams(db_session, rover, "Bears", "Newton", "Idle")

    _night(db_session, rover, "Irish Rover", "Christian", [(bears, 48), (newton, 45)], source="quizarium")
    _night(db_session, rover, "Irish Rover", "Anna", [(newton, 50), (bears, 30)])
    _night(db_session, rover, "Kneipe Nord", "Ben", [(newton, 20)], days_ago=40)
    _add_redeemed_qr(db_session, QRCode(code="qr1", points=2, redeemed_at_team=bears.id, used=True,
                          redeemed_at=datetime.now(), league_id=rover.id))
    db_session.commit()

    overall = league_standings(db_session, rover.id)
    # Newton: 2nd (8) + 1st (10) + 1st (10); Bears: 1st (10) + 2nd (8)
    assert _table(overall, "league_points", "quiz_points", "wins", "quiz_nights", "qr_points", "rank") == [
        ("Newton", 28, 115, 2, 3, 0, 1),
        ("Bears", 18, 78, 1, 2, 2, 2),
        ("Idle", 0, 0, 0, 0, 0, 3),
    ]

    at_rover = league_standings(db_session, rover.id, venue="irish rover")
    assert _table(at_rover, "league_points", "quiz_points") == [("Newton", 18, 95), ("Bears", 18, 78)]
    assert [t["rank"] for t in at_rover] == [1, 2]

    month = league_standings(db_session, rover.id, cutoff=datetime.now() - timedelta(days=30))
    assert month[0]["name"] == "Newton" and month[0]["league_points"] == 18


def test_equal_quiz_points_share_placement_and_points(db_session):
    league = _league(db_session)
    a, b, c, d = _teams(db_session, league, "A", "B", "C", "D")
    _night(db_session, league, "Pub", "Q", [(a, 50), (b, 40), (c, 40), (d, 30)])

    standings = league_standings(db_session, league.id)
    # 1st 10, shared 2nd 8 + 8, 3rd is skipped so D is 4th with 5
    assert _table(standings, "league_points", "rank") == [("A", 10, 1), ("B", 8, 2), ("C", 8, 2), ("D", 5, 4)]


def test_low_placements_get_participation_point(db_session):
    league = _league(db_session)
    teams = _teams(db_session, league, *[f"T{i:02d}" for i in range(1, 11)])
    _night(db_session, league, "Pub", "Q", [(team, 100 - i) for i, team in enumerate(teams)])

    points = [t["league_points"] for t in league_standings(db_session, league.id)]
    assert points == [10, 8, 6, 5, 4, 3, 2, 1, 1, 1]


def test_tiebreaker_order_quiz_points_then_wins_then_name(db_session):
    league = _league(db_session)
    delta, bravo = _teams(db_session, league, "Delta", "Bravo")
    # Night 1: Delta 1st, Bravo 2nd. Night 2: Bravo 1st, Delta 2nd -> both 18 league points, 1 win.
    _night(db_session, league, "Pub", "Q", [(delta, 40), (bravo, 39)])
    _night(db_session, league, "Pub", "Q", [(bravo, 60), (delta, 30)])

    standings = league_standings(db_session, league.id)
    # Bravo beats Delta on quiz points (99 vs 70) - the "goal difference"
    assert _table(standings, "league_points", "quiz_points", "wins", "rank") == [
        ("Bravo", 18, 99, 1, 1), ("Delta", 18, 70, 1, 2)
    ]

    league2 = _league(db_session, "wins")
    w, x = _teams(db_session, league2, "Winner", "Steady")
    other, = _teams(db_session, league2, "Other")
    # Both end on 18 league points and 80 quiz points; Winner has 1 win, Steady 0.
    _night(db_session, league2, "Pub", "Q", [(w, 50), (x, 40), (other, 10)])   # W 10, S 8
    _night(db_session, league2, "Pub", "Q", [(other, 60), (x, 40), (w, 30)])  # O 10, S 8, W 6
    _night(db_session, league2, "Pub", "Q", [(x, 0), (w, 0), (other, 0)])     # all share 1st
    standings = league_standings(db_session, league2.id)
    winner, steady = (next(t for t in standings if t["name"] == n) for n in ("Winner", "Steady"))
    assert (winner["league_points"], winner["quiz_points"]) == (steady["league_points"], steady["quiz_points"]) == (26, 80)
    assert winner["wins"] == 2 and steady["wins"] == 1
    assert winner["rank"] < steady["rank"]


def test_complete_tie_shares_rank_and_sorts_by_name(db_session):
    league = _league(db_session)
    zed, abe = _teams(db_session, league, "Zed", "Abe")
    _night(db_session, league, "Pub", "Q", [(zed, 10), (abe, 10)])

    assert _table(league_standings(db_session, league.id), "rank") == [("Abe", 1), ("Zed", 1)]


def test_custom_placement_table(db_session):
    league = _league(db_session, placement_points=[25, 18, 15])
    a, b, c, d = _teams(db_session, league, "A", "B", "C", "D")
    _night(db_session, league, "Pub", "Q", [(a, 4), (b, 3), (c, 2), (d, 1)])

    assert _table(league_standings(db_session, league.id), "league_points") == [
        ("A", 25), ("B", 18), ("C", 15), ("D", 15)
    ]


def test_qr_points_do_not_change_ranking_by_default(db_session):
    league = _league(db_session)
    a, b = _teams(db_session, league, "A", "B")
    _night(db_session, league, "Pub", "Q", [(a, 30), (b, 20)])
    _add_redeemed_qr(db_session, QRCode(code="qr-b", points=500, redeemed_at_team=b.id, used=True,
                          redeemed_at=datetime.now(), league_id=league.id))
    db_session.commit()

    standings = league_standings(db_session, league.id)
    assert _table(standings, "league_points", "qr_points", "rank") == [("A", 10, 0, 1), ("B", 8, 500, 2)]


def test_qr_points_break_ties_after_quiz_points_when_enabled(db_session):
    league = _league(db_session)
    a, b = _teams(db_session, league, "A", "B")
    _night(db_session, league, "Pub", "Q", [(a, 30), (b, 30)])
    _add_redeemed_qr(db_session, QRCode(code="qr-b", points=3, redeemed_at_team=b.id, used=True,
                          redeemed_at=datetime.now(), league_id=league.id))
    db_session.commit()

    assert _table(league_standings(db_session, league.id), "rank") == [("A", 1), ("B", 1)]

    league.qr_points_tiebreaker = True
    db_session.commit()
    assert _table(league_standings(db_session, league.id), "rank") == [("B", 1), ("A", 2)]

    # QR points never outrank quiz points, even when enabled
    c, = _teams(db_session, league, "C")
    _night(db_session, league, "Pub", "Q", [(c, 31)])
    _add_redeemed_qr(db_session, QRCode(code="qr-c", points=0, redeemed_at_team=c.id, used=True,
                          redeemed_at=datetime.now(), league_id=league.id))
    _night(db_session, league, "Pub", "Q", [(a, 1)])
    _night(db_session, league, "Pub", "Q", [(b, 0)])
    standings = league_standings(db_session, league.id)
    # A and B: 20 league points; A 31 quiz points vs B 30 -> A ahead despite B's QR points
    assert [t["name"] for t in standings] == ["A", "B", "C"]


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


def test_migration_adds_league_scoring_columns_on_legacy_schema():
    engine = create_engine("sqlite:///:memory:")
    with engine.connect() as conn:
        conn.execute(text("CREATE TABLE leagues (id INTEGER PRIMARY KEY, name VARCHAR(100), slug VARCHAR(120))"))
        conn.execute(text("INSERT INTO leagues (id, name, slug) VALUES (1, 'Old', 'old')"))
        conn.commit()
        add_league_scoring_columns(conn, bind=engine)
        add_league_scoring_columns(conn, bind=engine)  # idempotent
        columns = {c["name"] for c in inspect(engine).get_columns("leagues")}
        row = conn.execute(text("SELECT placement_points, qr_points_tiebreaker FROM leagues")).one()
    assert {"placement_points", "qr_points_tiebreaker"} <= columns
    assert row[0] is None and not row[1]


def test_night_ranks_use_estimate_as_tiebreak():
    assert night_ranks([(30, 12), (30, 5), (28, 1)]) == [2, 1, 3]
    # a team with an estimate beats a team without; two without share
    assert night_ranks([(30, None), (30, 40), (30, None)]) == [2, 1, 2]
    # equal deviations still share
    assert night_ranks([(30, 5), (30, 5), (31, None)]) == [2, 2, 1]


def test_assign_ranks_sums_rounds_and_checks_total():
    from app.quiz_results import ResultValidationError, validate_rows
    rows = validate_rows([ResultRow("A", None, round_scores=[5, 6, None]), ResultRow("B", 11, round_scores=[5, 6])])
    assert [(r.points, r.rank) for r in rows] == [(11, 1), (11, 1)]
    with pytest.raises(ResultValidationError, match="sum_mismatch"):
        validate_rows([ResultRow("A", 12, round_scores=[5, 6])])


def test_score_sheet_migration_adds_columns():
    from app.db_migrations import add_score_sheet_columns
    engine = create_engine("sqlite:///:memory:")
    with engine.connect() as conn:
        conn.execute(text("CREATE TABLE events (id INTEGER PRIMARY KEY, name VARCHAR(100))"))
        conn.execute(text("CREATE TABLE event_results (id INTEGER PRIMARY KEY)"))
        conn.execute(text("CREATE TABLE leagues (id INTEGER PRIMARY KEY)"))
        conn.execute(text("INSERT INTO events (id, name) VALUES (1, 'old night')"))
        conn.commit()
        add_score_sheet_columns(conn, bind=engine)
        add_score_sheet_columns(conn, bind=engine)  # idempotent
        inspector = inspect(engine)
        assert "status" in {c["name"] for c in inspector.get_columns("events")}
        assert {"round_scores", "tiebreak"} <= {c["name"] for c in inspector.get_columns("event_results")}
        assert "result_rounds" in {c["name"] for c in inspector.get_columns("leagues")}
        assert conn.execute(text("SELECT status FROM events WHERE id = 1")).scalar() == "published"


def test_round_sums_keep_submitted_precision():
    from app.quiz_results import validate_rows
    rows = validate_rows([ResultRow("A", 0.375, round_scores=[0.125, 0.25]),
                          ResultRow("B", None, round_scores=[0.1, 0.2])])
    assert rows[0].points == 0.375
    assert rows[1].points == 0.3
