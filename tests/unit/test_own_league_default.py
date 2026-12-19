#!/usr/bin/env python3
"""#325: players start in the league they play in, never in the empty built-in league."""
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.league_context import get_active_leagues, scoped_selected_league
from app.models import Base, League, Team, TeamMembership, User


@pytest.fixture()
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine)()
    try:
        yield session
    finally:
        session.close()


def _world(db):
    default = League(name="Default League", slug="default", is_active=True)
    rover = League(name="Irish Rover", slug="irish-rover", is_active=True)
    other = League(name="Anchor", slug="anchor", is_active=True)
    anna = User(username="anna", email="anna@example.com", hashed_password="x")
    db.add_all([default, rover, other, anna])
    db.commit()
    team = Team(name="Quizzly Bears", league_id=rover.id)
    db.add_all([team, Team(name="Deckhands", league_id=other.id)])
    db.commit()
    db.add(TeamMembership(user_id=anna.id, team_id=team.id))
    db.commit()
    return default, rover, other, anna


def test_member_starts_in_the_league_of_their_team(db):
    _default, rover, other, anna = _world(db)
    assert scoped_selected_league(db, None, anna.id).id == rover.id
    # An explicit choice still wins.
    assert scoped_selected_league(db, other.id, anna.id).id == other.id


def test_empty_default_league_is_no_choice_once_a_real_league_exists(db):
    default, _rover, other, _anna = _world(db)
    assert default.id not in [league.id for league in get_active_leagues(db)]
    # Without a team the first real league, not the empty one.
    assert scoped_selected_league(db, None).id == other.id


def test_default_league_stays_when_it_is_in_use_or_the_only_one(db):
    default = League(name="Default League", slug="default", is_active=True)
    db.add(default)
    db.commit()
    assert [league.id for league in get_active_leagues(db)] == [default.id]
    assert scoped_selected_league(db, None).id == default.id
    db.add_all([League(name="Rover", slug="rover", is_active=True), Team(name="Old Team", league_id=default.id)])
    db.commit()
    assert default.id in [league.id for league in get_active_leagues(db)]
    assert scoped_selected_league(db, None).id == default.id
