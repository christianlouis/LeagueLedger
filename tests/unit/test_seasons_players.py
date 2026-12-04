#!/usr/bin/env python3
"""Seasons (halfway standings) and the individual player table."""
from datetime import date, datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.models import Base, Event, EventPlayer, League, Season, Team, TeamMembership, User
from app.players import parse_player_names, player_standings, record_user_attendance
from app.quiz_results import (
    ResultRow,
    find_or_create_quiz_night,
    find_quiz_night,
    league_standings,
    replace_results,
)
from app.seasons import (
    STAGE_HALFWAY,
    SeasonValidationError,
    current_season,
    default_halfway,
    resolve_season,
    season_window,
    validate_season,
)
from app.team_claim import TeamChoiceError, claimable_teams, resolve_team_choice


@pytest.fixture()
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine)()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture()
def league(db):
    league = League(name="Rover League", slug="rover", is_active=True)
    db.add(league)
    db.commit()
    return league


def night(db, league, day, rows, venue="Irish Rover"):
    event = Event(league_id=league.id, name=f"Quiz {day}", location=venue,
                  event_date=datetime.combine(day, datetime.min.time()), source="manual")
    db.add(event)
    db.flush()
    replace_results(db, event, league, rows)
    db.commit()
    return event


# --- seasons ----------------------------------------------------------------

def test_default_halfway_of_calendar_year_is_end_of_june():
    assert default_halfway(date(2027, 1, 1), date(2027, 12, 31)) == date(2027, 6, 30)


def test_default_halfway_stays_inside_short_season():
    start, end = date(2027, 3, 10), date(2027, 3, 20)
    assert start <= default_halfway(start, end) <= end


@pytest.mark.parametrize("args,code", [
    (("", date(2027, 1, 1), date(2027, 12, 31), None), "name"),
    (("S", date(2027, 1, 1), date(2027, 12, 31), None), "name"),
    (("Season", None, date(2027, 12, 31), None), "dates"),
    (("Season", date(2027, 2, 1), date(2027, 1, 1), None), "end_before_start"),
    (("Season", date(2027, 1, 1), date(2027, 12, 31), date(2028, 1, 5)), "halfway_outside"),
])
def test_validate_season_rejects(args, code):
    with pytest.raises(SeasonValidationError) as exc:
        validate_season(*args)
    assert str(exc.value) == code


def test_current_season_and_resolution(db, league):
    old = Season(league_id=league.id, name="2026", start_date=date(2026, 1, 1), end_date=date(2026, 12, 31))
    new = Season(league_id=league.id, name="2027", start_date=date(2027, 1, 1), end_date=date(2027, 12, 31))
    db.add_all([old, new])
    db.commit()
    assert current_season(db, league.id, today=date(2027, 5, 1)).name == "2027"
    assert current_season(db, league.id, today=date(2026, 5, 1)).name == "2026"
    # Between/after seasons: latest started one; before all: the earliest.
    assert current_season(db, league.id, today=date(2028, 2, 1)).name == "2027"
    assert current_season(db, league.id, today=date(2025, 2, 1)).name == "2026"
    assert resolve_season(db, league.id, str(old.id)).name == "2026"
    assert resolve_season(db, league.id, "all") is None
    assert resolve_season(db, league.id, "9999") is not None  # unknown id -> current


def test_halfway_window_counts_only_first_half(db, league):
    season = Season(league_id=league.id, name="2027", start_date=date(2027, 1, 1), end_date=date(2027, 12, 31))
    db.add(season)
    db.commit()
    night(db, league, date(2026, 12, 17), [ResultRow("Old Timers", 50)])  # before the season
    night(db, league, date(2027, 1, 14), [ResultRow("A", 40), ResultRow("B", 30)])
    night(db, league, date(2027, 6, 30), [ResultRow("B", 40), ResultRow("A", 30)])  # last June quiz counts
    night(db, league, date(2027, 7, 8), [ResultRow("B", 40), ResultRow("A", 30)])

    full = season_window(season)
    half = season_window(season, STAGE_HALFWAY)
    assert half.label_end == date(2027, 6, 30)

    halfway = league_standings(db, league.id, cutoff=half.cutoff, until=half.until)
    assert [(t["name"], t["league_points"], t["quiz_nights"]) for t in halfway] == [("A", 18, 2), ("B", 18, 2)]
    whole = league_standings(db, league.id, cutoff=full.cutoff, until=full.until)
    assert [t["name"] for t in whole] == ["B", "A"]
    assert "Old Timers" not in [t["name"] for t in whole]  # no activity in the season -> not listed


# --- players ----------------------------------------------------------------

def test_parse_player_names():
    assert parse_player_names("Anna, Ben; anna\nChris ,  ") == ["Anna", "Ben", "Chris"]
    assert parse_player_names(["  Dora  ", "", None, "dora"]) == ["Dora"]
    assert parse_player_names(None) == []


def test_player_switching_teams_gets_points_of_each_team(db, league):
    night(db, league, date(2027, 1, 14), [
        ResultRow("Quizzly Bears", 50, players=["Matin", "Neil"]),
        ResultRow("Padraic's Lot", 40, players=["Padraic"]),
    ])
    # Matin switches to Padraic's team, which wins this time.
    night(db, league, date(2027, 1, 28), [
        ResultRow("Quizzly Bears", 30, players=["Neil"]),
        ResultRow("Padraic's Lot", 45, players=["Padraic", "matin"]),
    ])
    table = {p["name"]: p for p in player_standings(db, league.id)}
    assert table["Matin"]["league_points"] == 20  # 10 (Bears win) + 10 (Lot win)
    assert table["Matin"]["wins"] == 2
    assert table["Matin"]["quiz_nights"] == 2
    assert set(table["Matin"]["teams"]) == {"Quizzly Bears", "Padraic's Lot"}
    assert table["Neil"]["league_points"] == 18
    assert table["Padraic"]["league_points"] == 18
    ranks = {p["name"]: p["rank"] for p in player_standings(db, league.id)}
    assert ranks["Matin"] == 1
    # Neil and Padraic: equal league points; Padraic has more quiz points (85 vs 80)
    assert ranks["Padraic"] == 2 and ranks["Neil"] == 3


def test_resaving_results_replaces_typed_players_but_keeps_checkins(db, league):
    user = User(username="ralf", email="r@example.com")
    db.add(user)
    db.commit()
    event = night(db, league, date(2027, 1, 14), [ResultRow("A", 40, players=["Anna", "Ben"]), ResultRow("B", 30)])
    team_b = db.query(Team).filter_by(name="B").one()
    record_user_attendance(db, event, user, team_b.id, source="checkin")
    db.commit()
    replace_results(db, event, league, [ResultRow("A", 40, players=["Anna"]), ResultRow("B", 30, players=[])])
    db.commit()
    names = sorted(p.name for p in db.query(EventPlayer).filter_by(event_id=event.id))
    assert names == ["Anna", "ralf"]


def test_results_without_players_field_leave_players_alone(db, league):
    event = night(db, league, date(2027, 1, 14), [ResultRow("A", 40, players=["Anna"])])
    replace_results(db, event, league, [ResultRow("A", 41)])  # webhook without players
    db.commit()
    assert [p.name for p in db.query(EventPlayer).filter_by(event_id=event.id)] == ["Anna"]


def test_typed_name_matching_username_links_account(db, league):
    user = User(username="MatinK", email="m@example.com")
    db.add(user)
    db.commit()
    event = night(db, league, date(2027, 1, 14), [ResultRow("A", 40, players=["matink"])])
    player = db.query(EventPlayer).filter_by(event_id=event.id).one()
    assert player.user_id == user.id and player.name == "MatinK"


def test_private_players_are_hidden(db, league):
    user = User(username="shy", email="s@example.com", privacy_settings={"points": "private"})
    db.add(user)
    db.commit()
    night(db, league, date(2027, 1, 14), [ResultRow("A", 40, players=["shy", "Loud"])])
    assert [p["name"] for p in player_standings(db, league.id)] == ["Loud"]


def test_checkin_without_result_does_not_score(db, league):
    user = User(username="early", email="e@example.com")
    db.add(user)
    db.commit()
    team = Team(name="A", league_id=league.id)
    db.add(team)
    db.flush()
    event = find_or_create_quiz_night(db, league, "Irish Rover", date(2027, 1, 14))
    record_user_attendance(db, event, user, team.id, source="checkin")
    db.commit()
    assert player_standings(db, league.id) == []


def test_quiz_night_is_reused_by_venue_and_day(db, league):
    first = find_or_create_quiz_night(db, league, "Irish  Rover", date(2027, 1, 14))
    again = find_or_create_quiz_night(db, league, "irish rover", date(2027, 1, 14))
    other = find_or_create_quiz_night(db, league, "Irish Rover", date(2027, 1, 15))
    assert first.id == again.id != other.id
    assert find_quiz_night(db, league.id, "Irish Rover", date(2027, 1, 14), only_without_results=True).id == first.id


def test_attendance_moves_player_to_new_team(db, league):
    user = User(username="mover", email="mv@example.com")
    a, b = Team(name="A", league_id=league.id), Team(name="B", league_id=league.id)
    db.add_all([user, a, b])
    db.flush()
    event = find_or_create_quiz_night(db, league, "Irish Rover", date(2027, 1, 14))
    record_user_attendance(db, event, user, a.id, source="checkin")
    record_user_attendance(db, event, user, b.id, source="checkin")
    db.commit()
    rows = db.query(EventPlayer).filter_by(event_id=event.id).all()
    assert len(rows) == 1 and rows[0].team_id == b.id


# --- team claiming -----------------------------------------------------------

def test_team_choice_claims_unregistered_team_and_creates_new_ones(db, league):
    alice = User(username="alice", email="a@example.com")
    bob = User(username="bob", email="b@example.com")
    typed = Team(name="Typed By Quizmaster", league_id=league.id)
    db.add_all([alice, bob, typed])
    db.commit()
    assert [t.name for t in claimable_teams(db, league.id)] == ["Typed By Quizmaster"]

    team = resolve_team_choice(db, alice, league.id, str(typed.id), None)
    membership = db.query(TeamMembership).filter_by(user_id=alice.id, team_id=team.id).one()
    assert membership.is_captain and team.owner_id == alice.id
    assert claimable_teams(db, league.id) == []

    with pytest.raises(TeamChoiceError):
        resolve_team_choice(db, bob, league.id, str(typed.id), None)  # registered, not open
    # Typing an existing (registered) team's name does not sneak bob in either.
    with pytest.raises(TeamChoiceError):
        resolve_team_choice(db, bob, league.id, None, "typed by QUIZMASTER")

    new = resolve_team_choice(db, bob, league.id, None, "  Bob's   Brains ")
    assert new.name == "Bob's Brains" and new.league_id == league.id
    assert resolve_team_choice(db, bob, league.id, str(new.id), None).id == new.id


def test_team_choice_requires_a_choice(db, league):
    user = User(username="x", email="x@example.com")
    db.add(user)
    db.commit()
    with pytest.raises(TeamChoiceError):
        resolve_team_choice(db, user, league.id, "", "")
    other = League(name="Other", slug="other")
    db.add(other)
    db.flush()
    foreign = Team(name="Foreign", league_id=other.id)
    db.add(foreign)
    db.commit()
    with pytest.raises(TeamChoiceError):
        resolve_team_choice(db, user, league.id, str(foreign.id), None)


# --- privacy and data-integrity fixes (review of PR #198) ---------------------

@pytest.mark.parametrize("setting", ["friends", "private"])
def test_only_public_points_reach_the_player_table(db, league, setting):
    user = User(username="semi", email="semi@example.com", privacy_settings={"points": setting})
    db.add(user)
    db.commit()
    night(db, league, date(2027, 1, 14), [ResultRow("A", 40, players=["semi", "Loud"])])
    assert [p["name"] for p in player_standings(db, league.id)] == ["Loud"]


def test_inactive_users_are_hidden(db, league):
    user = User(username="gone", email="g@example.com", is_active=False)
    db.add(user)
    db.commit()
    night(db, league, date(2027, 1, 14), [ResultRow("A", 40, players=["gone", "Loud"])])
    assert [p["name"] for p in player_standings(db, league.id)] == ["Loud"]


def test_player_table_shows_current_username_not_snapshot(db, league):
    user = User(username="OldName", email="o@example.com")
    db.add(user)
    db.commit()
    night(db, league, date(2027, 1, 14), [ResultRow("A", 40, players=["oldname"])])
    user.username = "NewName"
    db.commit()
    assert [p["name"] for p in player_standings(db, league.id)] == ["NewName"]


def test_webhook_roster_only_replaces_teams_that_sent_one(db, league):
    event = night(db, league, date(2027, 1, 14), [
        ResultRow("A", 40, players=["Anna"]),
        ResultRow("B", 30, players=["Ben"]),
    ])
    # Second delivery: A sends a new roster, B sends none -> Ben stays.
    replace_results(db, event, league, [ResultRow("A", 41, players=["Alex"]), ResultRow("B", 31)])
    db.commit()
    names = sorted(p.name for p in db.query(EventPlayer).filter_by(event_id=event.id))
    assert names == ["Alex", "Ben"]


def test_typed_players_of_teams_without_result_are_dropped(db, league):
    event = night(db, league, date(2027, 1, 14), [
        ResultRow("A", 40, players=["Anna"]),
        ResultRow("B", 30, players=["Ben"]),
    ])
    replace_results(db, event, league, [ResultRow("A", 40)])  # B removed from results
    db.commit()
    assert [p.name for p in db.query(EventPlayer).filter_by(event_id=event.id)] == ["Anna"]


def test_converting_typed_row_to_checkin_updates_source(db, league):
    user = User(username="Matin", email="mk@example.com")
    db.add(user)
    db.commit()
    event = night(db, league, date(2027, 1, 14), [ResultRow("A", 40, players=["Matin"])])
    team = db.query(Team).filter_by(name="A").one()
    player = db.query(EventPlayer).filter_by(event_id=event.id).one()
    record_user_attendance(db, event, user, team.id, source="checkin")
    db.commit()
    db.refresh(player)
    assert player.source == "checkin" and player.user_id == user.id


def test_checkin_night_has_stable_key_and_is_adoptable(db, league):
    from app.quiz_results import adoptable_checkin_night, night_key

    event = find_or_create_quiz_night(db, league, "Irish Rover", date(2027, 1, 14))
    db.commit()
    assert event.external_id == night_key(league.id, "irish  rover", date(2027, 1, 14))
    assert adoptable_checkin_night(db, league.id, "Irish Rover", date(2027, 1, 14)).id == event.id
    # A night someone typed by hand (no check-in key) is not taken over by a webhook.
    typed = night(db, league, date(2027, 1, 21), [ResultRow("A", 40)])
    assert adoptable_checkin_night(db, league.id, "Irish Rover", date(2027, 1, 21)) is None
    assert typed.external_id is None


def test_concurrent_night_creation_reuses_existing_row(db, league):
    """A duplicate insert (the other request won the race) falls back to the existing night."""
    from app.quiz_results import night_key

    day = date(2027, 2, 11)
    winner = Event(league_id=league.id, name="Quiz", location="Irish Rover",
                   event_date=datetime.combine(day, datetime.min.time()), source="manual",
                   external_id=night_key(league.id, "Irish Rover", day))
    db.add(winner)
    db.commit()
    assert find_or_create_quiz_night(db, league, "Irish Rover", day).id == winner.id
    assert db.query(Event).filter_by(league_id=league.id).count() == 1


def test_second_claimer_joins_instead_of_becoming_captain(db, league):
    alice = User(username="alice2", email="a2@example.com")
    bob = User(username="bob2", email="b2@example.com")
    typed = Team(name="Typed", league_id=league.id, is_open=True)
    db.add_all([alice, bob, typed])
    db.commit()
    resolve_team_choice(db, alice, league.id, str(typed.id), None)
    db.commit()
    resolve_team_choice(db, bob, league.id, str(typed.id), None)
    db.commit()
    captains = db.query(TeamMembership).filter_by(team_id=typed.id, is_captain=True).all()
    assert [m.user_id for m in captains] == [alice.id]


def test_deleted_player_is_not_republished_by_a_later_roster(db, league):
    from app.players import deleted_name_key

    user = User(username="Matin", email="del@example.com")
    db.add(user)
    db.commit()
    event = night(db, league, date(2027, 1, 14), [ResultRow("A", 40, players=["Matin", "Neil"])])
    # What account deletion does to the row (see auth.delete_account):
    row = db.query(EventPlayer).filter_by(user_id=user.id).one()
    row.name, row.name_key = f"deleted_user_{user.id}", deleted_name_key(row.name_key)
    user.username, user.is_active = f"deleted_user_{user.id}", False
    # A typed player who happens to be called like the placeholder does not collide.
    db.add(EventPlayer(event_id=event.id, team_id=row.team_id, name=f"deleted_user_{user.id}",
                       name_key=f"deleted_user_{user.id}", source="manual"))
    db.commit()
    replace_results(db, event, league, [ResultRow("A", 41, players=["matin", "Neil"])])
    db.commit()
    names = [p["name"] for p in player_standings(db, league.id)]
    assert "Matin" not in names and "matin" not in names and "Neil" in names


def test_moving_a_checkin_night_updates_its_key(db, league):
    from app.quiz_results import night_key, refresh_night_key

    event = find_or_create_quiz_night(db, league, "Irish Rover", date(2027, 1, 14))
    db.commit()
    event.event_date = datetime(2027, 1, 15)
    refresh_night_key(db, event)
    db.commit()
    assert event.external_id == night_key(league.id, "Irish Rover", date(2027, 1, 15))
    # A new check-in for the old slot opens a fresh night instead of the moved one.
    fresh = find_or_create_quiz_night(db, league, "Irish Rover", date(2027, 1, 14))
    assert fresh.id != event.id
    # Moving onto a slot whose key is taken drops the key instead of failing.
    event.event_date = datetime(2027, 1, 14)
    refresh_night_key(db, event)
    db.commit()
    assert event.external_id is None
