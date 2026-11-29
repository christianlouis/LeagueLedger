#!/usr/bin/env python3
import re
from datetime import date

import pytest

from app.models import Event, EventResult, League, LeagueQuizmaster, Team, User


@pytest.fixture()
def setup(db_session):
    rover = League(name="Irish Rover", slug="irish-rover", is_active=True)
    other = League(name="Other League", slug="other", is_active=True)
    qm = User(username="anna", email="anna@example.com", first_name="Anna")
    outsider = User(username="bob", email="bob@example.com")
    db_session.add_all([rover, other, qm, outsider])
    db_session.commit()
    db_session.add(LeagueQuizmaster(league_id=rover.id, user_id=qm.id, venue="Irish Rover"))
    db_session.add(Team(name="Quizzly Bears", league_id=rover.id))
    db_session.commit()
    return {"rover": rover, "other": other, "qm": qm, "outsider": outsider}


def login(client, user):
    client.get(f"/_test/login/{user.id}")


def form_token(client, url="/quizmaster/results/new"):
    page = client.get(url)
    assert page.status_code == 200, page.text
    return re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1), page


def submission(token, league, **overrides):
    data = {
        "csrf_token": token,
        "league_id": str(league.id),
        "venue": "Irish Rover",
        "name": "Pub Quiz",
        "event_date": date.today().isoformat(),
        "quizmaster_name": "Anna",
        "team_name": ["Quizzly Bears", "New Team", ""],
        "points": ["10", "7,5", ""],
        "rank": ["", "", ""],
    }
    data.update(overrides)
    return data


def test_anonymous_user_redirected_to_login(client):
    response = client.get("/quizmaster/results/new", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"].startswith("/auth/login")


def test_non_quizmaster_sees_hint(client, setup):
    login(client, setup["outsider"])
    response = client.get("/quizmaster/")
    assert response.status_code == 403
    assert "quizmaster" in response.text.lower()


def test_quizmaster_enters_results(client, db_session, setup):
    login(client, setup["qm"])
    token, page = form_token(client)
    assert 'value="Irish Rover" readonly' in page.text
    assert "Quizzly Bears" in page.text  # team suggestions

    response = client.post("/quizmaster/results/new", data=submission(token, setup["rover"]),
                           follow_redirects=False)

    assert response.status_code == 303, response.text
    event = db_session.query(Event).one()
    assert event.source == "manual"
    assert event.quizmaster_id == setup["qm"].id
    results = db_session.query(EventResult).order_by(EventResult.rank).all()
    assert [(r.team.name, r.points, r.rank) for r in results] == [
        ("Quizzly Bears", 10.0, 1), ("New Team", 7.5, 2)
    ]
    assert db_session.query(Team).filter(Team.league_id == setup["rover"].id).count() == 2


def test_missing_csrf_token_rejected(client, db_session, setup):
    login(client, setup["qm"])
    form_token(client)
    data = submission("forged", setup["rover"])

    response = client.post("/quizmaster/results/new", data=data)

    assert response.status_code == 403
    assert db_session.query(Event).count() == 0


def test_quizmaster_cannot_post_for_other_venue_or_league(client, db_session, setup):
    login(client, setup["qm"])
    token, _ = form_token(client)

    other_venue = client.post("/quizmaster/results/new",
                              data=submission(token, setup["rover"], venue="Somewhere Else"))
    other_league = client.post("/quizmaster/results/new", data=submission(token, setup["other"]))

    assert other_venue.status_code == 403
    assert other_league.status_code == 403
    assert db_session.query(Event).count() == 0


def test_validation_errors_keep_input(client, db_session, setup):
    login(client, setup["qm"])
    token, _ = form_token(client)

    response = client.post("/quizmaster/results/new", data=submission(
        token, setup["rover"], team_name=["A", "a"], points=["1", "2"], rank=["", ""]))

    assert response.status_code == 400
    assert 'value="A"' in response.text
    assert db_session.query(Event).count() == 0


def test_quizmaster_edits_own_event(client, db_session, setup):
    login(client, setup["qm"])
    token, _ = form_token(client)
    client.post("/quizmaster/results/new", data=submission(token, setup["rover"]))
    event = db_session.query(Event).one()

    edit_url = f"/quizmaster/events/{event.id}/edit"
    token, page = form_token(client, edit_url)
    assert 'value="7.5"' in page.text
    response = client.post(edit_url, data=submission(
        token, setup["rover"], team_name=["Quizzly Bears"], points=["3"], rank=["1"]), follow_redirects=False)

    assert response.status_code == 303
    db_session.expire_all()
    assert [(r.team.name, r.points) for r in db_session.query(EventResult)] == [("Quizzly Bears", 3.0)]


def test_other_user_cannot_edit_event(client, db_session, setup):
    event = Event(name="Quiz", league_id=setup["rover"].id, location="Irish Rover",
                  event_date=date.today(), source="manual", quizmaster_id=setup["qm"].id)
    db_session.add(event)
    db_session.commit()
    login(client, setup["outsider"])

    response = client.get(f"/quizmaster/events/{event.id}/edit", follow_redirects=False)
    assert response.status_code == 303


def test_form_renders_in_german_and_english(client, setup):
    login(client, setup["qm"])
    assert "Ergebnisse speichern" in client.get("/quizmaster/results/new?lang=de").text
    assert "Save results" in client.get("/quizmaster/results/new?lang=en").text
