#!/usr/bin/env python3
"""Team page with real data (#211) and the public league page (#212)."""
from datetime import date, datetime, timedelta

import pytest

from app.models import Event, EventPlayer, League, Season, Team, User, VenueBrand
from app.quiz_results import ResultRow, replace_results
from app.team_stats import team_overview


@pytest.fixture()
def rover(db_session):
    league = League(name="Irish Rover", slug="irish-rover", is_active=True, result_rounds=2,
                    publisher_name="Irish Rover Hamburg")
    db_session.add(league)
    db_session.commit()
    year = date.today().year
    db_session.add(Season(league_id=league.id, name=f"Rover League {year}", start_date=date(year, 1, 1),
                          end_date=date(year, 12, 31), halfway_date=date(year, 6, 30)))
    db_session.commit()
    return league


def night(db_session, league, when, rows, status="published"):
    event = Event(name="Pub Quiz", league_id=league.id, location="Irish Rover", source="manual",
                  event_date=when, quizmaster_name="Dirk", status=status)
    db_session.add(event)
    db_session.flush()
    replace_results(db_session, event, league, [
        ResultRow(name, None, round_scores=rounds) for name, rounds in rows])
    db_session.commit()
    return event


def team(db_session, league, name):
    return db_session.query(Team).filter_by(league_id=league.id, name=name).one()


def this_year(month, day):
    return datetime(date.today().year, month, day, 19)


def test_team_overview_uses_booked_results_only(db_session, rover):
    first = night(db_session, rover, this_year(1, 7), [("Quizzly Bears", [9, 9]), ("Pub Fiction", [8, 7])])
    night(db_session, rover, this_year(1, 21), [("Pub Fiction", [10, 6]), ("Quizzly Bears", [5, 5])])
    night(db_session, rover, this_year(2, 4), [("Pub Fiction", [1, 1]), ("Quizzly Bears", [9, 9])],
          status="draft")
    bears = team(db_session, rover, "Quizzly Bears")
    db_session.add(EventPlayer(event_id=first.id, team_id=bears.id, name="Anna Maria Müller", name_key="anna maria muller"))
    db_session.commit()

    overview = team_overview(db_session, bears)
    assert len(overview["nights"]) == 2  # the draft night does not count
    last, older = overview["nights"]
    assert last["placement"] == 2 and last["quiz_points"] == 10 and last["teams"] == 2
    assert older["placement"] == 1 and older["players"] == ["Anna M."]
    assert overview["wins"] == 1
    assert overview["best_round"]["points"] == 9
    assert overview["standing"]["league_points"] == 18  # 10 + 8 from the default table
    assert overview["average_quiz_points"] == 14


def test_team_page_shows_nights_and_no_invented_numbers(client, db_session, rover):
    night(db_session, rover, this_year(1, 7), [("Quizzly Bears", [9, 9]), ("Pub Fiction", [8, 7])])
    bears = team(db_session, rover, "Quizzly Bears")
    page = client.get(f"/teams/{bears.id}?lang=en")
    assert page.status_code == 200
    text = page.text
    for invented in ("25 points (2nd place)", "18.7 points", "3 wins in a row", "Music Trivia Night",
                     "Robert Brown", "August 12, 2023", "March 22, 2023"):
        assert invented not in text
    assert "Place 1 of 2" in text
    assert this_year(1, 7).strftime("%d.%m.%Y") in text
    assert "/leaderboard/nights/" in text


def test_team_page_without_results_says_so(client, db_session, rover):
    lonely = Team(name="Newbies", league_id=rover.id, is_active=True)
    db_session.add(lonely)
    db_session.commit()
    page = client.get(f"/teams/{lonely.id}?lang=en")
    assert page.status_code == 200
    assert "No result in this season yet" in page.text
    assert "no booked quiz night yet" in page.text


def test_hidden_player_is_not_listed_on_team_page(db_session, rover):
    first = night(db_session, rover, this_year(1, 7), [("Quizzly Bears", [9, 9])])
    bears = team(db_session, rover, "Quizzly Bears")
    shy = User(username="shy", email="shy@example.com", privacy_settings={"points": "private"})
    db_session.add(shy)
    db_session.commit()
    db_session.add(EventPlayer(event_id=first.id, team_id=bears.id, user_id=shy.id, name="shy", name_key="shy"))
    db_session.commit()
    assert team_overview(db_session, bears)["nights"][0]["players"] == []


def test_league_page_shows_tables_nights_and_dates(client, db_session, rover):
    played = night(db_session, rover, this_year(1, 7), [("Quizzly Bears", [9, 9]), ("Pub Fiction", [8, 7])])
    upcoming = Event(name="Pub Quiz", league_id=rover.id, location="Irish Rover", status="planned",
                     event_date=datetime.combine(date.today() + timedelta(days=10), datetime.min.time()) + timedelta(hours=19))
    db_session.add(upcoming)
    db_session.commit()
    page = client.get("/leagues/irish-rover?lang=en")
    assert page.status_code == 200
    text = page.text
    assert "Quizzly Bears" in text and "Pub Fiction" in text
    assert f"/leaderboard/nights/{played.id}" in text
    assert upcoming.event_date.strftime("%d.%m.%Y") in text
    assert 'property="og:title"' in text
    assert f"/leaderboard/nights/{played.id}/share-square.png" in text  # og:image


def test_league_page_hides_drafts_and_unknown_slugs(client, db_session, rover):
    night(db_session, rover, this_year(1, 7), [("Secret Squad", [9, 9])], status="draft")
    assert "Secret Squad" not in client.get("/leagues/irish-rover").text
    assert client.get("/leagues/nope").status_code == 404
    rover.is_active = False
    db_session.commit()
    assert client.get("/leagues/irish-rover").status_code == 404


def test_league_page_uses_pub_colours_and_logo(client, db_session, rover):
    db_session.add(VenueBrand(league_id=rover.id, venue="Irish Rover", background_color="#111111",
                              accent_color="#eaad1e", logo_png=b"\x89PNG fake"))
    db_session.commit()
    night(db_session, rover, this_year(1, 7), [("Quizzly Bears", [9, 9])])
    text = client.get("/leagues/irish-rover").text
    assert "#111111" in text and "#eaad1e" in text
    logo = client.get("/leagues/irish-rover/logo.png")
    assert logo.status_code == 200 and logo.headers["content-type"] == "image/png"


def test_brand_colour_is_sanitised(client, db_session, rover):
    db_session.add(VenueBrand(league_id=rover.id, venue="Irish Rover",
                              background_color="red;}</style>", accent_color=None))
    db_session.commit()
    night(db_session, rover, this_year(1, 7), [("Quizzly Bears", [9, 9])])
    text = client.get("/leagues/irish-rover").text
    assert "red;}" not in text and "#123c30" in text


def test_old_leaderboard_link_redirects_to_league_page(client, db_session, rover):
    response = client.get(f"/leaderboard/?league_id={rover.id}", follow_redirects=False)
    assert response.status_code == 301
    assert response.headers["location"] == "/leagues/irish-rover"
    # With filters the full leaderboard stays.
    filtered = client.get(f"/leaderboard/?league_id={rover.id}&view=players", follow_redirects=False)
    assert filtered.status_code == 200
