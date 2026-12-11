#!/usr/bin/env python3
"""CSV export of nights, season table and player table (#225)."""
import csv
import io
from datetime import date, datetime

import pytest

from app.csv_export import BOM, csv_text, safe_cell
from app.models import Event, EventPlayer, League, LeagueQuizmaster, Pub, PubPublican, Season, User, VenuePublican
from app.quiz_results import ResultRow, replace_results


@pytest.fixture()
def world(db_session):
    db = db_session
    rover = League(name="Irish Rover", slug="irish-rover", is_active=True, result_rounds=2)
    other = League(name="Shamrock", slug="shamrock", is_active=True)
    db.add_all([rover, other])
    db.commit()
    db.add(Season(league_id=rover.id, name="Saison 2027", start_date=date(2027, 1, 1), end_date=date(2027, 12, 31)))
    users = {name: User(username=name, email=f"{name}@example.com", is_active=True)
             for name in ("admin", "dirk", "ralf", "paula", "martin", "nobody", "anna", "hidden")}
    users["admin"].is_admin = True
    users["anna"].chosen_display_name = "Quiz Queen"
    users["hidden"].privacy_settings = {"points": "private"}
    db.add_all(users.values())
    db.commit()
    pub = Pub(name="Irish Rover", slug="rover-pub")
    db.add(pub)
    db.commit()
    rover.pub_id = pub.id
    db.add_all([
        LeagueQuizmaster(league_id=rover.id, user_id=users["dirk"].id, venue="Irish Rover"),
        VenuePublican(league_id=rover.id, user_id=users["ralf"].id, venue="Irish Rover"),
        PubPublican(pub_id=pub.id, user_id=users["paula"].id),
        LeagueQuizmaster(league_id=other.id, user_id=users["martin"].id, venue="Shamrock"),
    ])
    db.commit()

    event = Event(name="Pub Quiz", league_id=rover.id, location="Irish Rover", source="manual",
                  event_date=datetime(2027, 1, 7, 19), status="published", quizmaster_id=users["dirk"].id)
    db.add(event)
    db.flush()
    replace_results(db, event, rover, [
        ResultRow("=HYPERLINK(\"http://evil\")", None, round_scores=[9, 9.5], tiebreak=None,
                  players=["Anna Müller"]),
        ResultRow("Pub Fiction", None, round_scores=[8, 8], tiebreak=2),
        ResultRow("Brainiacs", None, round_scores=[8, 8], tiebreak=5),
    ])
    db.commit()
    teams = {result.team.name: result.team_id for result in event.results}
    db.add_all([
        EventPlayer(event_id=event.id, team_id=teams["Pub Fiction"], user_id=users["anna"].id, name="Anna Old",
                    name_key="anna old", source="checkin"),
        EventPlayer(event_id=event.id, team_id=teams["Brainiacs"], user_id=users["hidden"].id, name="Hidden Harry",
                    name_key="hidden harry", source="checkin"),
    ])
    db.commit()
    return {"rover": rover, "other": other, "event_id": event.id,
            **{name: user.id for name, user in users.items()}}


def login(client, user_id):
    client.get(f"/_test/login/{user_id}")


def rows_of(response):
    assert response.content.startswith(BOM.encode("utf-8"))
    text = response.content.decode("utf-8")[1:]
    return list(csv.reader(io.StringIO(text), delimiter=";"))


# --- cells ---------------------------------------------------------------------

@pytest.mark.parametrize("value, expected", [
    ("=1+1", "'=1+1"), ("+49 170", "'+49 170"), ("-Team", "'-Team"), ("@SUM(A1)", "'@SUM(A1)"),
    ("\tTab", "'\tTab"), ("\rCR", "'\rCR"), ("Quizzly Bears", "Quizzly Bears"), (None, ""),
    (12, "12"), (-3, "-3"), (12.0, "12"), (12.5, "12,5"), (1234567.25, "1234567,25"),
])
def test_safe_cell(value, expected):
    assert safe_cell(value) == expected


def test_csv_text_uses_bom_and_semicolon():
    text = csv_text(["A", "B"], [["x;y", 1.5]])
    assert text.startswith(BOM)
    assert text[1:].splitlines() == ["A;B", '"x;y";1,5']


# --- permissions -----------------------------------------------------------------

URLS = ["/leaderboard/nights/{event}/export.csv", "/leagues/irish-rover/export/table.csv",
        "/leagues/irish-rover/export/players.csv"]


@pytest.mark.parametrize("url", URLS)
@pytest.mark.parametrize("who", ["admin", "dirk", "ralf", "paula"])
def test_authorised_people_can_download(client, world, url, who):
    login(client, world[who])
    response = client.get(url.format(event=world["event_id"]))
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert "attachment" in response.headers["content-disposition"]


@pytest.mark.parametrize("url", URLS)
@pytest.mark.parametrize("who", [None, "nobody", "martin", "anna"])
def test_everyone_else_gets_403(client, world, url, who):
    if who:
        login(client, world[who])
    assert client.get(url.format(event=world["event_id"])).status_code == 403


def test_unknown_league_or_night_is_404(client, world):
    login(client, world["admin"])
    assert client.get("/leagues/nope/export/table.csv").status_code == 404
    assert client.get("/leaderboard/nights/9999/export.csv").status_code == 404


def test_draft_night_is_404_for_people_who_cannot_see_it(client, world, db_session):
    event = db_session.get(Event, world["event_id"])
    event.status = "draft"
    db_session.commit()
    login(client, world["nobody"])
    assert client.get(f"/leaderboard/nights/{world['event_id']}/export.csv").status_code == 404
    login(client, world["ralf"])
    assert client.get(f"/leaderboard/nights/{world['event_id']}/export.csv").status_code == 200


# --- content ---------------------------------------------------------------------

def test_night_csv_content_and_escaping(client, world):
    login(client, world["dirk"])
    response = client.get(f"/leaderboard/nights/{world['event_id']}/export.csv?lang=de")
    assert 'filename="irish-rover-2027-01-07-irish-rover.csv"' in response.headers["content-disposition"]
    rows = rows_of(response)
    assert rows[0] == ["Platz", "Team", "Runde 1", "Runde 2", "Schätzung ±", "Summe", "Ligapunkte"]
    assert rows[1][:6] == ["1", "'=HYPERLINK(\"http://evil\")", "9", "9,5", "", "18,5"]
    assert rows[2][:2] == ["2", "Pub Fiction"] and rows[2][4] == "2"
    assert rows[3][:2] == ["3", "Brainiacs"]


def test_night_csv_in_english(client, world):
    login(client, world["admin"])
    rows = rows_of(client.get(f"/leaderboard/nights/{world['event_id']}/export.csv?lang=en"))
    assert rows[0] == ["Place", "Team", "Round 1", "Round 2", "Estimate ±", "Total", "League points"]


def test_season_csv_matches_the_league_page(client, world):
    login(client, world["ralf"])
    response = client.get("/leagues/irish-rover/export/table.csv?lang=de")
    assert "irish-rover-table-saison-2027-" in response.headers["content-disposition"]
    rows = rows_of(response)
    assert rows[0] == ["Platz", "Team", "Abende", "Siege", "Quizpunkte", "Ligapunkte"]
    assert [row[1] for row in rows[1:]] == ["'=HYPERLINK(\"http://evil\")", "Pub Fiction", "Brainiacs"]
    assert rows[1][0] == "1" and rows[1][2] == "1" and rows[1][3] == "1"


def test_player_csv_uses_public_names_and_hides_private_players(client, world):
    login(client, world["paula"])
    response = client.get("/leagues/irish-rover/export/players.csv?lang=de")
    assert "irish-rover-players-saison-2027-" in response.headers["content-disposition"]
    text = response.content.decode("utf-8")
    assert "Anna M." in text and "Anna Müller" not in text
    assert "Quiz Queen" in text and "Anna Old" not in text
    assert "Hidden Harry" not in text and "hidden" not in text
    rows = rows_of(response)
    assert rows[0][:3] == ["Platz", "Spieler", "Teams"]
    names = {row[1]: row for row in rows[1:]}
    assert names["Anna M."][2] == "'=HYPERLINK(\"http://evil\")"


# --- buttons ---------------------------------------------------------------------

def test_download_buttons_only_for_authorised_people(client, world):
    night_url = f"/leaderboard/nights/{world['event_id']}"
    assert "export.csv" not in client.get(night_url).text
    assert "export/table.csv" not in client.get("/leagues/irish-rover").text
    login(client, world["martin"])
    assert "export/table.csv" not in client.get("/leagues/irish-rover").text
    login(client, world["dirk"])
    assert f"{night_url}/export.csv" in client.get(night_url).text
    page = client.get("/leagues/irish-rover").text
    assert "/leagues/irish-rover/export/table.csv" in page and "/leagues/irish-rover/export/players.csv" in page
    home = client.get("/quizmaster/").text
    assert f"{night_url}/export.csv" in home
    assert "/leagues/irish-rover/export/players.csv" in home
