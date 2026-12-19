#!/usr/bin/env python3
"""Publicans own a venue: they manage its quizmasters, rights and every night there."""
import re
from datetime import date, datetime

import pytest

from app.models import Event, EventChange, EventResult, League, LeagueQuizmaster, Team, User, VenuePublican
from app.quiz_results import can_edit_event, can_merge_teams


@pytest.fixture()
def rover(db_session):
    league = League(name="Irish Rover", slug="irish-rover", is_active=True)
    ralf = User(username="ralf", email="ralf@example.com")
    dirk = User(username="dirk", email="dirk@example.com")
    martin = User(username="martin", email="martin@example.com")
    stranger = User(username="stranger", email="s@example.com")
    db_session.add_all([league, ralf, dirk, martin, stranger])
    db_session.commit()
    db_session.add(VenuePublican(league_id=league.id, user_id=ralf.id, venue="Irish Rover"))
    db_session.add(LeagueQuizmaster(league_id=league.id, user_id=dirk.id, venue="Irish Rover"))
    db_session.commit()
    return {"league": league, "ralf": ralf, "dirk": dirk, "martin": martin, "stranger": stranger}


def login(client, user):
    client.get(f"/_test/login/{user.id}")


def token_of(page):
    return re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)


def dirk_night(db_session, rover):
    event = Event(name="Pub Quiz", league_id=rover["league"].id, location="Irish Rover",
                  event_date=datetime(2027, 1, 7, 19), source="manual", quizmaster_id=rover["dirk"].id)
    db_session.add(event)
    db_session.flush()
    db_session.add(EventResult(event_id=event.id, team_id=_team(db_session, rover).id, points=30, rank=1))
    db_session.commit()
    return event


def _team(db_session, rover):
    team = Team(name="Quizzly Bears", league_id=rover["league"].id)
    db_session.add(team)
    db_session.flush()
    return team


def test_publican_can_edit_every_night_at_the_venue(db_session, rover):
    event = dirk_night(db_session, rover)
    assert can_edit_event(db_session, rover["ralf"], event)
    assert can_edit_event(db_session, rover["dirk"], event)
    db_session.add(LeagueQuizmaster(league_id=rover["league"].id, user_id=rover["martin"].id, venue="Irish Rover"))
    db_session.commit()
    assert not can_edit_event(db_session, rover["martin"], event)
    assert not can_edit_event(db_session, rover["stranger"], event)


def test_extra_rights_for_quizmasters(db_session, rover):
    event = dirk_night(db_session, rover)
    grant = LeagueQuizmaster(league_id=rover["league"].id, user_id=rover["martin"].id, venue="Irish Rover",
                             can_edit_all_nights=True, can_merge_teams=True)
    db_session.add(grant)
    db_session.commit()
    assert can_edit_event(db_session, rover["martin"], event)
    assert can_merge_teams(db_session, rover["martin"], rover["league"].id)
    assert can_merge_teams(db_session, rover["ralf"], rover["league"].id)
    assert not can_merge_teams(db_session, rover["dirk"], rover["league"].id)


def test_publican_sees_and_enters_results(client, db_session, rover):
    dirk_night(db_session, rover)
    login(client, rover["ralf"])
    home = client.get("/quizmaster/?lang=en")
    assert home.status_code == 200
    assert "Quizmasters and roles" in home.text and "venue=Irish%20Rover" in home.text
    assert "/quizmaster/events/" in home.text  # Dirk's night is listed and editable

    form = client.get("/quizmaster/results/new")
    response = client.post("/quizmaster/results/new", data={
        "csrf_token": token_of(form), "league_id": str(rover["league"].id), "venue": "Irish Rover",
        "name": "Pub Quiz", "event_date": date(2027, 1, 21).isoformat(), "quizmaster_name": "Ralf",
        "team_name": ["Pub Fiction"], "points": ["25"], "action": "publish",
    }, follow_redirects=False)
    assert response.status_code == 303, response.text
    event = db_session.query(Event).filter(Event.quizmaster_id == rover["ralf"].id).one()
    change = db_session.query(EventChange).filter_by(event_id=event.id).one()
    assert (change.action, change.user_id) == ("created", rover["ralf"].id)


def test_publican_adds_quizmaster_with_rights_and_removes_them(client, db_session, rover):
    login(client, rover["ralf"])
    url = f"/quizmaster/venue?league_id={rover['league'].id}&venue=Irish+Rover&lang=en"
    page = client.get(url)
    assert page.status_code == 200
    assert "dirk" in page.text
    response = client.post("/quizmaster/venue/quizmasters", data={
        "csrf_token": token_of(page), "league_id": str(rover["league"].id), "venue": "Irish Rover",
        "account": "martin@example.com", "can_merge_teams": "1",
    }, follow_redirects=False)
    assert response.status_code == 303
    grant = db_session.query(LeagueQuizmaster).filter_by(user_id=rover["martin"].id).one()
    assert (grant.venue, grant.can_merge_teams, grant.can_edit_all_nights, grant.created_by) == (
        "Irish Rover", True, False, rover["ralf"].id)

    response = client.post(f"/quizmaster/venue/quizmasters/{grant.id}", data={
        "csrf_token": token_of(page), "league_id": str(rover["league"].id), "venue": "Irish Rover",
        "can_edit_all_nights": "1", "action": "save",
    }, follow_redirects=False)
    assert response.status_code == 303
    db_session.expire_all()
    grant = db_session.get(LeagueQuizmaster, grant.id)
    assert (grant.can_edit_all_nights, grant.can_merge_teams) == (True, False)

    response = client.post(f"/quizmaster/venue/quizmasters/{grant.id}", data={
        "csrf_token": token_of(page), "league_id": str(rover["league"].id), "venue": "Irish Rover",
        "action": "remove",
    }, follow_redirects=False)
    assert response.status_code == 303
    assert db_session.query(LeagueQuizmaster).filter_by(user_id=rover["martin"].id).count() == 0


def test_unknown_account_is_explained(client, db_session, rover):
    login(client, rover["ralf"])
    page = client.get(f"/quizmaster/venue?league_id={rover['league'].id}&venue=Irish+Rover")
    response = client.post("/quizmaster/venue/quizmasters?lang=en", data={
        "csrf_token": token_of(page), "league_id": str(rover["league"].id), "venue": "Irish Rover",
        "account": "nobody",
    })
    assert response.status_code == 400
    assert "register first" in response.text


def test_quizmaster_and_strangers_cannot_manage_venue(client, db_session, rover):
    for user in (rover["dirk"], rover["stranger"]):
        login(client, user)
        response = client.get(f"/quizmaster/venue?league_id={rover['league'].id}&venue=Irish+Rover",
                              follow_redirects=False)
        assert response.status_code == 303


def test_publican_cannot_touch_grants_of_another_venue(client, db_session, rover):
    other = LeagueQuizmaster(league_id=rover["league"].id, user_id=rover["martin"].id, venue="Shamrock")
    db_session.add(other)
    db_session.commit()
    login(client, rover["ralf"])
    page = client.get(f"/quizmaster/venue?league_id={rover['league'].id}&venue=Irish+Rover")
    response = client.post(f"/quizmaster/venue/quizmasters/{other.id}", data={
        "csrf_token": token_of(page), "league_id": str(rover["league"].id), "venue": "Irish Rover",
        "action": "remove",
    }, follow_redirects=False)
    assert response.status_code == 303
    assert db_session.get(LeagueQuizmaster, other.id) is not None


def test_rights_end_when_league_is_archived(db_session, rover):
    event = dirk_night(db_session, rover)
    db_session.add(LeagueQuizmaster(league_id=rover["league"].id, user_id=rover["martin"].id, venue="Irish Rover",
                                    can_edit_all_nights=True, can_merge_teams=True))
    rover["league"].is_active = False
    db_session.commit()
    for name in ("dirk", "martin", "ralf"):
        assert not can_edit_event(db_session, rover[name], event)
        assert not can_merge_teams(db_session, rover[name], rover["league"].id)


def test_ambiguous_account_is_not_granted(client, db_session, rover):
    # One person's username is another person's email address.
    db_session.add(User(username="martin@example.com", email="other@example.com"))
    db_session.commit()
    login(client, rover["ralf"])
    page = client.get(f"/quizmaster/venue?league_id={rover['league'].id}&venue=Irish+Rover&lang=en")
    response = client.post("/quizmaster/venue/quizmasters", data={
        "csrf_token": token_of(page), "league_id": str(rover["league"].id), "venue": "Irish Rover",
        "account": "martin@example.com",
    }, follow_redirects=False)
    assert response.status_code == 400
    assert "different accounts" in response.text or "verschiedenen Konten" in response.text
    assert db_session.query(LeagueQuizmaster).filter(LeagueQuizmaster.user_id != rover["dirk"].id).count() == 0
