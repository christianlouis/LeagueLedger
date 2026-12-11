#!/usr/bin/env python3
"""Pub TV page ``/leagues/<slug>/tv`` (#224)."""
from datetime import date, datetime, timedelta

import pytest

from app.models import Event, EventPlayer, League, Season, Team, VenueBrand
from app.quiz_results import ResultRow, replace_results
from app.views.leagues import TV_INTERVAL_DEFAULT, TV_INTERVAL_MAX, TV_INTERVAL_MIN, tv_interval


@pytest.fixture()
def rover(db_session):
    league = League(name="Irish Rover", slug="irish-rover", is_active=True, result_rounds=2)
    db_session.add(league)
    db_session.commit()
    year = date.today().year
    db_session.add(Season(league_id=league.id, name=f"Rover League {year}", start_date=date(year, 1, 1),
                          end_date=date(year, 12, 31), halfway_date=date(year, 6, 30)))
    db_session.commit()
    return league


def night(db_session, league, when, rows, status="published"):
    event = Event(name="Pub Quiz", league_id=league.id, location="Irish Rover", source="manual",
                  event_date=when, quizmaster_name="Dirk Geheim", status=status)
    db_session.add(event)
    db_session.flush()
    replace_results(db_session, event, league, [ResultRow(name, None, round_scores=rounds) for name, rounds in rows])
    db_session.commit()
    return event


def first_of_year():
    return datetime(date.today().year, 1, 7, 19)


def test_tv_shows_table_latest_night_and_next_dates(client, db_session, rover):
    night(db_session, rover, first_of_year(), [("Quizzly Bears", [9, 9]), ("Pub Fiction", [8, 7])])
    upcoming = Event(name="Pub Quiz", league_id=rover.id, location="Irish Rover", status="planned",
                     event_date=datetime.combine(date.today() + timedelta(days=10), datetime.min.time())
                     + timedelta(hours=19, minutes=30))
    db_session.add(upcoming)
    db_session.commit()

    page = client.get("/leagues/irish-rover/tv?lang=de")
    assert page.status_code == 200
    text = page.text
    assert "Quizzly Bears" in text and "Pub Fiction" in text
    assert 'data-slide="table"' in text and 'data-slide="latest"' in text
    assert 'data-slide="upcoming"' in text and 'data-slide="qr"' in text
    assert upcoming.event_date.strftime("%d.%m.%Y") in text and "19:30 Uhr" in text
    assert "/static/js/tv.js" in text
    assert f'data-interval="{TV_INTERVAL_DEFAULT}"' in text
    # Fullscreen: no navbar, no footer of the site, no inline script.
    assert "<nav" not in text and "main.js" not in text
    assert "<script>" not in text and "onclick" not in text


def test_tv_unknown_or_archived_league_is_404(client, db_session, rover):
    assert client.get("/leagues/nope/tv").status_code == 404
    assert client.get("/leagues/nope/tv.json").status_code == 404
    assert client.get("/leagues/nope/tv/qr.png").status_code == 404
    rover.is_active = False
    db_session.commit()
    assert client.get("/leagues/irish-rover/tv").status_code == 404


def test_tv_shows_no_players_drafts_or_quizmaster(client, db_session, rover):
    played = night(db_session, rover, first_of_year(), [("Quizzly Bears", [9, 9])])
    bears = db_session.query(Team).filter_by(league_id=rover.id, name="Quizzly Bears").one()
    db_session.add(EventPlayer(event_id=played.id, team_id=bears.id, name="Anna Maria Müller",
                               name_key="anna maria muller"))
    db_session.commit()
    night(db_session, rover, first_of_year() + timedelta(days=14), [("Secret Squad", [10, 10])], status="draft")

    text = client.get("/leagues/irish-rover/tv").text
    assert "Quizzly Bears" in text
    assert "Secret Squad" not in text
    assert "Anna" not in text and "Müller" not in text
    assert "Dirk Geheim" not in text
    json_text = client.get("/leagues/irish-rover/tv.json").text
    assert "Anna" not in json_text and "Quizzly" not in json_text


def test_tv_json_version_changes_with_new_results(client, db_session, rover):
    first = client.get("/leagues/irish-rover/tv.json")
    assert first.status_code == 200 and first.headers["cache-control"] == "no-store"
    before = first.json()["version"]
    assert client.get("/leagues/irish-rover/tv.json").json()["version"] == before
    night(db_session, rover, first_of_year(), [("Quizzly Bears", [9, 9])])
    assert client.get("/leagues/irish-rover/tv.json").json()["version"] != before


def test_tv_without_results_still_renders(client, rover):
    page = client.get("/leagues/irish-rover/tv?lang=en")
    assert page.status_code == 200
    assert "No results in this season yet." in page.text
    assert 'data-slide="latest"' not in page.text


def test_tv_uses_pub_colours_and_logo(client, db_session, rover):
    db_session.add(VenueBrand(league_id=rover.id, venue="Irish Rover", background_color="#111111",
                              accent_color="#eaad1e", logo_png=b"\x89PNG fake"))
    db_session.commit()
    text = client.get("/leagues/irish-rover/tv").text
    assert "--tv-bg: #111111" in text and "--tv-accent: #eaad1e" in text
    assert "/leagues/irish-rover/logo.png" in text


def test_tv_default_colours_and_sanitised_brand(client, db_session, rover):
    db_session.add(VenueBrand(league_id=rover.id, venue="Irish Rover",
                              background_color="red;}</style><script>", accent_color=None))
    db_session.commit()
    text = client.get("/leagues/irish-rover/tv").text
    assert "red;}" not in text and "--tv-bg: #123c30" in text and "--tv-accent: #f5c067" in text


def test_tv_qr_code_is_a_png(client, rover):
    response = client.get("/leagues/irish-rover/tv/qr.png")
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.content.startswith(b"\x89PNG")


@pytest.mark.parametrize("raw, expected", [
    (None, TV_INTERVAL_DEFAULT), ("30", 30), ("1", TV_INTERVAL_MIN), ("99999", TV_INTERVAL_MAX),
    ("abc", TV_INTERVAL_DEFAULT), ("-5", TV_INTERVAL_MIN),
])
def test_tv_interval_is_clamped(raw, expected):
    assert tv_interval(raw) == expected


def test_tv_interval_parameter_reaches_the_page(client, rover):
    assert 'data-interval="45"' in client.get("/leagues/irish-rover/tv?interval=45").text
    assert f'data-interval="{TV_INTERVAL_MIN}"' in client.get("/leagues/irish-rover/tv?interval=2").text
