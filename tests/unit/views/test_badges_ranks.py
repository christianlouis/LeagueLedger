#!/usr/bin/env python3
"""Badges, named ranks, guest list and question sets (competitor analysis 2026-12)."""
import re
from datetime import date, datetime, time, timedelta

import pytest

from app.badges import team_badges
from app.league_tables import split_guests
from app.models import Event, League, LeagueQuizmaster, Team, User
from app.quiz_results import STATUS_PLANNED, ResultRow, replace_results
from app.ranks import RankTierError, default_tiers, league_tiers, parse_rank_tiers, rank_for
from app.schedule import clean_quiz_set, teams_who_played
from app.team_stats import team_overview


@pytest.fixture()
def rover(db_session):
    league = League(name="Irish Rover", slug="irish-rover", is_active=True, result_rounds=2)
    db_session.add(league)
    db_session.commit()
    return league


def night(db_session, league, when, rows, quiz_set=None, status="published"):
    """rows: (team, [round points]) or (team, [rounds], tiebreak)."""
    event = Event(name="Pub Quiz", league_id=league.id, location="Irish Rover", source="manual",
                  event_date=when, status=status, quiz_set=quiz_set)
    db_session.add(event)
    db_session.flush()
    replace_results(db_session, event, league, [
        ResultRow(row[0], None, round_scores=row[1], tiebreak=(row[2] if len(row) > 2 else None)) for row in rows])
    db_session.commit()
    return event


def team(db_session, league, name):
    return db_session.query(Team).filter_by(league_id=league.id, name=name).one()


def day(offset):
    return datetime.combine(date.today() - timedelta(days=offset), time(19))


def badges_of(db_session, league, name):
    overview = team_overview(db_session, team(db_session, league, name))
    return {badge["key"]: badge for badge in overview["badges"]}, overview


# --- Badges ---------------------------------------------------------------------

def test_badges_from_booked_results(db_session, rover):
    # Night 1: Bears last of four (bottom third) -> red lantern.
    night(db_session, rover, day(40), [("Bears", [1, 1]), ("Fiction", [5, 5]), ("Owls", [4, 4]), ("Cats", [3, 3])])
    # Night 2: Bears win clearly and lead every round -> comeback, win, clear win, teacher's pet.
    night(db_session, rover, day(30), [("Bears", [9, 9]), ("Fiction", [5, 5]), ("Owls", [4, 4]), ("Cats", [3, 3])])
    # Night 3: tie on points, Bears closer on the estimate -> back to back, nerves of steel, estimate ace.
    night(db_session, rover, day(20), [("Bears", [5, 5], 3), ("Fiction", [6, 4], 9), ("Owls", [1, 1], 20)])
    # Draft nights never count.
    night(db_session, rover, day(10), [("Bears", [0, 0]), ("Fiction", [9, 9]), ("Owls", [8, 8])], status="draft")

    badges, overview = badges_of(db_session, rover, "Bears")
    earned = {key for key, badge in badges.items() if badge["earned"]}
    assert earned == {"red_lantern", "comeback", "win", "clear_win", "every_round", "back_to_back",
                      "tiebreak_win", "estimate"}
    assert badges["win"]["count"] == 2
    assert badges["win"]["first"] == day(30)
    assert not badges["nights_5"]["earned"]

    fiction = {key for key, badge in badges_of(db_session, rover, "Fiction")[0].items() if badge["earned"]}
    assert fiction == {"win", "clear_win", "every_round", "runner_up"}  # night 1 was theirs


def test_night_milestones(db_session, rover):
    for offset in range(5):
        night(db_session, rover, day(50 - offset * 7), [("Bears", [2, 2]), ("Fiction", [3, 3])])
    badges, _ = badges_of(db_session, rover, "Bears")
    assert badges["nights_5"]["earned"] and badges["nights_5"]["first"] == day(50 - 4 * 7)
    assert badges["runner_up"]["count"] == 5
    assert not badges["red_lantern"]["earned"]  # two teams: last = second, not a lantern


def test_no_badges_without_nights():
    assert all(not badge["earned"] for badge in team_badges([], 1))


# --- Ranks ----------------------------------------------------------------------

def test_default_ranks_scale_with_points_for_a_win(rover):
    tiers = default_tiers(rover)
    assert tiers[0] == {"min": 0, "name": "Rookies", "default": True}
    assert [tier["min"] for tier in tiers[:3]] == [0, 10, 30]
    rover.placement_points = [20, 10, 5]
    assert default_tiers(rover)[1]["min"] == 20


def test_rank_progress():
    tiers = [{"min": 0, "name": "A"}, {"min": 10, "name": "B"}, {"min": 30, "name": "C"}]
    rank = rank_for(15, tiers)
    assert rank["name"] == "B" and rank["level"] == 2 and rank["levels"] == 3
    assert rank["missing"] == 15 and rank["progress"] == 25
    top = rank_for(99, tiers)
    assert top["name"] == "C" and top["next"] is None and top["progress"] == 100


def test_parse_rank_tiers():
    assert parse_rank_tiers("") is None
    assert parse_rank_tiers("50: Seanchaí\n0: Craic dealers\n 10 = Regulars ") == [
        {"min": 0, "name": "Craic dealers"}, {"min": 10, "name": "Regulars"}, {"min": 50, "name": "Seanchaí"}]
    for bad in ("5: Late starters", "0: A\n0: B", "no points here", "0: " + "x" * 41):
        with pytest.raises(RankTierError):
            parse_rank_tiers(bad)


def test_own_ranks_and_broken_stored_ranks(rover):
    rover.rank_tiers = [{"min": 0, "name": "Craic dealers"}, {"min": 20, "name": "Seanchaí"}]
    assert [tier["name"] for tier in league_tiers(rover)] == ["Craic dealers", "Seanchaí"]
    rover.rank_tiers = [{"min": 5, "name": "No zero"}]
    assert league_tiers(rover)[0]["name"] == "Rookies"  # unusable -> defaults


def test_team_page_shows_rank_badges_and_sets(client, db_session, rover):
    rover.rank_tiers = [{"min": 0, "name": "Craic dealers"}, {"min": 15, "name": "Seanchaí"}]
    db_session.commit()
    night(db_session, rover, day(14), [("Bears", [5, 5]), ("Fiction", [4, 4])], quiz_set="117")
    night(db_session, rover, day(7), [("Bears", [5, 5]), ("Fiction", [6, 6])], quiz_set="9")
    bears = team(db_session, rover, "Bears")
    page = client.get(f"/teams/{bears.id}?lang=en")
    assert page.status_code == 200
    text = page.text
    assert "Seanchaí" in text and "Rank 2 of 2" in text and "18 league points in total" in text
    assert "Highest rank reached." in text
    assert "Champions" in text and "Badges" in text
    assert "#9, #117" in text  # numeric sets in number order
    german = client.get(f"/teams/{bears.id}?lang=de").text
    assert "Abzeichen" in german and "Sieger" in german


def test_leaderboard_and_league_page_show_ranks(client, db_session, rover):
    night(db_session, rover, day(7), [("Bears", [5, 5]), ("Fiction", [4, 4])])
    page = client.get(f"/leaderboard/?league_id={rover.id}&view=teams&season=all&lang=en")
    assert page.status_code == 200
    assert "Contenders" in page.text  # Bears: 10 points = second default rank
    league_page = client.get("/leagues/irish-rover?lang=en")
    assert league_page.status_code == 200
    assert "Hall of Fame" in league_page.text and "from 400 pts" in league_page.text


# --- Guest list -----------------------------------------------------------------

def test_split_guests_reranks_regulars(rover):
    table = [
        {"id": 1, "name": "A", "rank": 1, "quiz_nights": 3, "wins": 1},
        {"id": 2, "name": "B", "rank": 2, "quiz_nights": 1, "wins": 0},
        {"id": 3, "name": "C", "rank": 3, "quiz_nights": 2, "wins": 0},
        {"id": 4, "name": "D", "rank": 3, "quiz_nights": 2, "wins": 0},
        {"id": 5, "name": "E", "rank": 5, "quiz_nights": 1, "wins": 1},
    ]
    assert split_guests(rover, [dict(row) for row in table]) == ([dict(row) for row in table], [])
    rover.guest_min_nights = 2
    regulars, guests = split_guests(rover, [dict(row) for row in table])
    assert [(row["name"], row["rank"]) for row in regulars] == [("A", 1), ("C", 2), ("D", 2), ("E", 4)]
    assert [(row["name"], row["rank"]) for row in guests] == [("B", None)]


def test_guest_list_on_pages_and_json(client, db_session, rover):
    rover.guest_min_nights = 2
    db_session.commit()
    night(db_session, rover, day(14), [("Bears", [5, 5]), ("Fiction", [4, 4])])
    night(db_session, rover, day(7), [("Bears", [5, 5]), ("Fiction", [6, 6]), ("Day trippers", [1, 1])])
    data = client.get("/api/public/leagues/irish-rover/standings?season=all").json()
    assert [row["name"] for row in data["teams"]] == ["Bears", "Fiction"]
    assert [row["name"] for row in data["guests"]] == ["Day trippers"]
    assert data["guests"][0]["rank"] is None
    board = client.get(f"/leaderboard/?league_id={rover.id}&view=teams&season=all&lang=en").text
    assert "Guests (1)" in board
    trippers = team(db_session, rover, "Day trippers")
    assert "Guest in this season" in client.get(f"/teams/{trippers.id}?lang=en").text


# --- Question sets --------------------------------------------------------------

def test_clean_quiz_set():
    assert clean_quiz_set(" #117 ") == "117"
    assert clean_quiz_set("Xmas   3") == "Xmas 3"
    assert clean_quiz_set("") is None and clean_quiz_set("#") is None
    assert len(clean_quiz_set("x" * 80)) == 40


def test_season_plan_warns_when_set_was_played(client, db_session, rover):
    qm = User(username="anna", email="anna@example.com")
    db_session.add(qm)
    db_session.commit()
    db_session.add(LeagueQuizmaster(league_id=rover.id, user_id=qm.id, venue="Irish Rover"))
    night(db_session, rover, day(14), [("Bears", [5, 5]), ("Fiction", [4, 4])], quiz_set="117")
    planned = Event(name="Pub Quiz", league_id=rover.id, location="Irish Rover", source="manual",
                    event_date=datetime.combine(date.today() + timedelta(days=7), time(19)), status=STATUS_PLANNED)
    db_session.add(planned)
    db_session.commit()
    assert teams_who_played(db_session, rover.id, "117") == ["Bears", "Fiction"]

    client.get(f"/_test/login/{qm.id}")
    page = client.get(f"/quizmaster/schedule?league_id={rover.id}&lang=en")
    tok = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
    moved = client.post(f"/quizmaster/schedule/{planned.id}/move", follow_redirects=False, data={
        "csrf_token": tok, "date": planned.event_date.date().isoformat(), "time": "19:00",
        "quizmaster": "Anna", "quiz_set": "#117"})
    assert moved.status_code == 303
    db_session.expire_all()
    assert db_session.get(Event, planned.id).quiz_set == "117"
    page = client.get(f"/quizmaster/schedule?league_id={rover.id}&lang=en")
    assert "Set #117 was already played by: Bears, Fiction" in page.text
    assert "quiz_set=117" in page.text  # "Enter results" carries the set over
    form = client.get(f"/quizmaster/results/new?league_id={rover.id}&quiz_set=117&lang=en")
    assert 'name="quiz_set" value="117"' in form.text


def test_guest_list_uses_the_whole_history_not_the_season():
    from types import SimpleNamespace

    from app.league_tables import split_guests
    league = SimpleNamespace(guest_min_nights=3)
    season = [{"id": 1, "rank": 1, "quiz_nights": 1, "wins": 0}, {"id": 2, "rank": 2, "quiz_nights": 1, "wins": 0}]
    record = {1: (20, 0), 2: (1, 0)}  # team 1 is a regular from earlier seasons
    regulars, guests = split_guests(league, [dict(e) for e in season], record)
    assert [e["id"] for e in regulars] == [1] and [e["id"] for e in guests] == [2]
    regulars, guests = split_guests(league, [dict(e) for e in season])
    assert regulars == []
