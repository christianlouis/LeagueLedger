#!/usr/bin/env python3
from datetime import datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.models import (
    Base,
    Event,
    EventPlayer,
    EventResult,
    League,
    QRCode,
    QRRedemption,
    Team,
    TeamAlias,
    TeamMembership,
    User,
)
from app.quiz_results import ResultRow, league_standings, replace_results
from app.team_merge import TeamMergeError, find_by_alias, merge_teams, name_key, similar_teams


@pytest.fixture()
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


@pytest.fixture()
def rover(db):
    league = League(name="Irish Rover", slug="irish-rover", is_active=True)
    db.add(league)
    db.commit()
    return league


def night(db, league, day, rows):
    event = Event(name="Pub Quiz", league_id=league.id, location="Irish Rover",
                  event_date=datetime(2027, 1, day, 19), source="manual")
    db.add(event)
    db.flush()
    replace_results(db, event, league, [ResultRow(name, points) for name, points in rows])
    db.commit()
    return event


def test_name_key_ignores_case_umlauts_articles_and_punctuation():
    assert name_key("The Quizzly Bärs!") == name_key("quizzly baers")
    assert name_key("Die Besserwisser") == name_key("besserwisser")
    assert name_key("Team Rocket") == "rocket"


def test_same_name_written_differently_books_existing_team(db, rover):
    night(db, rover, 7, [("Quizzly Bärs", 30)])
    night(db, rover, 21, [("quizzly baers", 28)])
    assert db.query(Team).count() == 1


def test_similar_teams_suggests_lookalikes(db, rover):
    db.add_all([Team(name="Quizzly Bears", league_id=rover.id), Team(name="Pub Fiction", league_id=rover.id)])
    db.commit()
    assert [t.name for t in similar_teams(db, rover.id, "Quizly Bears")] == ["Quizzly Bears"]
    assert similar_teams(db, rover.id, "Brainiacs") == []


def test_merge_moves_everything_and_remembers_alias(db, rover):
    night(db, rover, 7, [("Quizzly Bears", 30), ("Pub Fiction", 25)])
    night(db, rover, 21, [("Grizzly Bears", 32), ("Pub Fiction", 20)])
    keep = db.query(Team).filter_by(name="Quizzly Bears").one()
    drop = db.query(Team).filter_by(name="Grizzly Bears").one()
    user = User(username="matin", email="m@example.com")
    db.add(user)
    db.flush()
    db.add(TeamMembership(user_id=user.id, team_id=drop.id, is_captain=True))
    second_event = db.query(Event).order_by(Event.id.desc()).first()
    db.add(EventPlayer(event_id=second_event.id, team_id=drop.id, name="Matin", name_key="matin"))
    code = QRCode(code="abc", points=2, league_id=rover.id, redeemed_at_team=drop.id, used=True)
    db.add(code)
    db.flush()
    db.add(QRRedemption(qr_code_id=code.id, code="abc", team_id=drop.id, points=2, league_id=rover.id))
    db.commit()
    assert len(drop.members) == 1  # loaded collection must not cascade-delete the moved member

    merge_teams(db, drop, keep)
    db.commit()

    assert db.query(Team).filter_by(name="Grizzly Bears").first() is None
    assert db.query(EventResult).filter_by(team_id=keep.id).count() == 2
    assert db.query(EventPlayer).one().team_id == keep.id
    assert db.query(TeamMembership).one().team_id == keep.id
    assert db.query(QRRedemption).one().team_id == keep.id
    assert db.query(TeamAlias).one().name == "Grizzly Bears"
    table = {e["name"]: e["league_points"] for e in league_standings(db, rover.id)}
    assert table == {"Quizzly Bears": 20, "Pub Fiction": 16}

    # The old spelling now books the team that stayed.
    night(db, rover, 28, [("Grizzly Bears", 10)])
    assert find_by_alias(db, rover.id, "Grizzly Bears").id == keep.id
    assert db.query(Team).count() == 2


def test_merge_refused_when_both_played_same_night(db, rover):
    night(db, rover, 7, [("A-Team", 30), ("B-Team", 25)])
    a = db.query(Team).filter_by(name="A-Team").one()
    b = db.query(Team).filter_by(name="B-Team").one()
    with pytest.raises(TeamMergeError, match="same_night"):
        merge_teams(db, b, a)
    with pytest.raises(TeamMergeError, match="same_team"):
        merge_teams(db, a, a)


def test_merge_keeps_user_redemption_when_both_teams_redeemed_same_code(db, rover):
    from app.redemptions import already_redeemed_by

    a = Team(name="Quizzly Bears", league_id=rover.id)
    b = Team(name="Grizzly Bears", league_id=rover.id)
    u1, u2 = User(username="u1", email="u1@example.com"), User(username="u2", email="u2@example.com")
    db.add_all([a, b, u1, u2])
    db.flush()
    code = QRCode(code="multi", points=2, league_id=rover.id, max_uses=5)
    db.add(code)
    db.flush()
    db.add(QRRedemption(qr_code_id=code.id, code="multi", team_id=a.id, user_id=u1.id, points=2, league_id=rover.id))
    db.add(QRRedemption(qr_code_id=code.id, code="multi", team_id=b.id, user_id=u2.id, points=2, league_id=rover.id))
    db.commit()
    merge_teams(db, b, a)
    db.commit()
    rows = db.query(QRRedemption).order_by(QRRedemption.id).all()
    assert [(r.user_id, r.team_id) for r in rows] == [(u1.id, a.id), (u2.id, None)]
    # u2 still cannot redeem the same code again for a third team
    c = Team(name="Third", league_id=rover.id)
    db.add(c)
    db.flush()
    assert already_redeemed_by(db, code, u2.id, c.id) == "user"
    table = {e["name"]: e["qr_points"] for e in league_standings(db, rover.id)}
    assert table["Quizzly Bears"] == 2


def test_inherited_owner_becomes_captain_of_target(db, rover):
    owner = User(username="owner", email="o@example.com")
    db.add(owner)
    db.flush()
    source = Team(name="Grizzly Bears", league_id=rover.id, owner_id=owner.id)
    target = Team(name="Quizzly Bears", league_id=rover.id)
    db.add_all([source, target])
    db.flush()
    db.add(TeamMembership(user_id=owner.id, team_id=source.id, is_captain=True))
    db.commit()
    merge_teams(db, source, target)
    db.commit()
    membership = db.query(TeamMembership).filter_by(user_id=owner.id).one()
    assert target.owner_id == owner.id
    assert membership.team_id == target.id and membership.is_captain


def test_team_choice_uses_alias_of_merged_team(db, rover):
    from app.team_claim import resolve_team_choice

    night(db, rover, 7, [("Quizzly Bears", 30)])
    night(db, rover, 21, [("Grizzly Bears", 28)])
    keep = db.query(Team).filter_by(name="Quizzly Bears").one()
    merge_teams(db, db.query(Team).filter_by(name="Grizzly Bears").one(), keep)
    db.commit()
    player = User(username="p", email="p@example.com")
    db.add(player)
    db.commit()
    chosen = resolve_team_choice(db, player, rover.id, None, "Grizzly Bears")
    assert chosen.id == keep.id
    assert db.query(Team).filter_by(name="Grizzly Bears").first() is None


def test_name_key_keeps_real_letters_and_normalises_combining_marks():
    assert name_key("Quiz α") != name_key("Quiz β")
    assert name_key("Bärs") == name_key("Bärs") == "baers"


def test_alias_stored_with_old_key_rule_still_resolves(db, rover):
    team = Team(name="Quizzly Bears", league_id=rover.id)
    db.add(team)
    db.flush()
    db.add(TeamAlias(league_id=rover.id, team_id=team.id, name="Quiz α", name_key="quiz"))
    db.commit()
    assert find_by_alias(db, rover.id, "Quiz α").id == team.id
