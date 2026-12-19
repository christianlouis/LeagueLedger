#!/usr/bin/env python3
"""Season plan UI, ICS feed, embed and public JSON (issue #213)."""
import re
from datetime import date, datetime, time, timedelta

import pytest

from app.models import Event, EventResult, League, LeagueQuizmaster, Team, User, VenuePublican
from app.quiz_results import STATUS_CANCELLED, STATUS_PLANNED, STATUS_PUBLISHED


@pytest.fixture()
def setup(db_session):
    rover = League(name="Irish Rover", slug="irish-rover", is_active=True)
    other = League(name="Other League", slug="other", is_active=True)
    archived = League(name="Old League", slug="old", is_active=False)
    qm = User(username="anna", email="anna@example.com", first_name="Anna")
    publican = User(username="ralf", email="ralf@example.com")
    outsider = User(username="bob", email="bob@example.com")
    db_session.add_all([rover, other, archived, qm, publican, outsider])
    db_session.commit()
    db_session.add(LeagueQuizmaster(league_id=rover.id, user_id=qm.id, venue="Irish Rover"))
    db_session.add(VenuePublican(league_id=rover.id, user_id=publican.id, venue="Irish Rover"))
    db_session.add(LeagueQuizmaster(league_id=other.id, user_id=outsider.id, venue="Elsewhere"))
    db_session.commit()
    return {"rover": rover, "other": other, "archived": archived, "qm": qm, "publican": publican,
            "outsider": outsider}


def login(client, user):
    client.get(f"/_test/login/{user.id}")


def token(client, league_id=None):
    url = "/quizmaster/schedule" + (f"?league_id={league_id}" if league_id else "")
    page = client.get(url)
    assert page.status_code == 200, page.text
    return re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)


def series(client, tok, league, **overrides):
    data = {"csrf_token": tok, "league_id": str(league.id), "venue": "Irish Rover", "name": "Pub Quiz",
            "start_date": (date.today() + timedelta(days=7)).isoformat(), "start_time": "19:00",
            "interval_days": "14", "until": "", "count": "4"}
    data.update(overrides)
    return client.post("/quizmaster/schedule/series", data=data, follow_redirects=False)


def planned(db_session):
    db_session.expire_all()
    return db_session.query(Event).order_by(Event.event_date).all()


def test_anonymous_redirected_to_login(client):
    response = client.get("/quizmaster/schedule", follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"].startswith("/auth/login")


def test_quizmaster_plans_a_series(client, db_session, setup):
    login(client, setup["qm"])
    tok = token(client)
    response = series(client, tok, setup["rover"])
    assert response.status_code == 303, response.text
    events = planned(db_session)
    assert len(events) == 4
    assert all(e.status == STATUS_PLANNED and e.event_date.time() == time(19, 0) for e in events)
    assert (events[1].event_date - events[0].event_date).days == 14
    page = client.get(response.headers["location"])
    assert "4 Quizabende geplant." in page.text
    assert "/leagues/irish-rover/calendar.ics" in page.text
    # Double submit: nothing new.
    series(client, tok, setup["rover"])
    assert len(planned(db_session)) == 4


def test_publican_may_plan_too(client, db_session, setup):
    login(client, setup["publican"])
    assert series(client, token(client), setup["rover"], count="1").status_code == 303
    assert len(planned(db_session)) == 1


def test_plan_rejected_for_other_venue_league_and_csrf(client, db_session, setup):
    login(client, setup["qm"])
    tok = token(client)
    assert series(client, tok, setup["rover"], venue="Elsewhere").status_code == 403
    assert series(client, tok, setup["other"]).status_code == 403
    assert series(client, "forged", setup["rover"]).status_code == 403
    assert series(client, tok, setup["rover"], start_date="2020-01-01").status_code == 400
    assert series(client, tok, setup["rover"], count="", until="").status_code == 400
    assert series(client, tok, setup["rover"], count="500").status_code == 400
    assert series(client, tok, setup["rover"], start_time="25:99").status_code == 400
    assert planned(db_session) == []


def test_move_cancel_restore(client, db_session, setup):
    login(client, setup["qm"])
    tok = token(client)
    series(client, tok, setup["rover"], count="2")
    first, second = planned(db_session)
    new_day = (date.today() + timedelta(days=8)).isoformat()
    response = client.post(f"/quizmaster/schedule/{first.id}/move",
                           data={"csrf_token": tok, "date": new_day, "time": "20:00"}, follow_redirects=False)
    assert response.status_code == 303
    db_session.refresh(first)
    assert first.event_date == datetime.combine(date.fromisoformat(new_day), time(20, 0))
    # Moving onto the other planned night's day is refused.
    clash = client.post(f"/quizmaster/schedule/{first.id}/move",
                        data={"csrf_token": tok, "date": second.event_date.date().isoformat(), "time": "19:00"})
    assert clash.status_code == 409

    assert client.post(f"/quizmaster/schedule/{second.id}/cancel", data={"csrf_token": tok},
                       follow_redirects=False).status_code == 303
    db_session.refresh(second)
    assert second.status == STATUS_CANCELLED
    page = client.get("/quizmaster/schedule").text
    assert "Abgesagt" in page and "Abend wiederherstellen" in page

    assert client.post(f"/quizmaster/schedule/{second.id}/restore", data={"csrf_token": tok},
                       follow_redirects=False).status_code == 303
    db_session.refresh(second)
    assert second.status == STATUS_PLANNED


def test_quizmaster_start_leads_with_the_next_night(client, db_session, setup):
    """#330: the start page shows the next planned night with the way to its results."""
    login(client, setup["qm"])
    assert 'id="next-night"' not in client.get("/quizmaster/").text
    series(client, token(client), setup["rover"], count="2")
    night = planned(db_session)[0]
    home = client.get("/quizmaster/").text
    card = home.split('id="next-night"')[1].split("</div>\n  ")[0]
    assert night.event_date.strftime("%d.%m.%Y") in card
    assert f"event_date={night.event_date.strftime('%Y-%m-%d')}" in home
    # Somebody without a role in that league gets no card for it.
    login(client, setup["outsider"])
    assert night.event_date.strftime("%Y-%m-%d") not in client.get("/quizmaster/").text


def test_outsider_cannot_touch_nights(client, db_session, setup):
    login(client, setup["qm"])
    series(client, token(client), setup["rover"], count="1")
    night = planned(db_session)[0]
    login(client, setup["outsider"])
    tok = token(client)
    response = client.post(f"/quizmaster/schedule/{night.id}/cancel", data={"csrf_token": tok},
                           follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/quizmaster/schedule"
    db_session.refresh(night)
    assert night.status == STATUS_PLANNED
    # And they do not see it in their (other league's) plan.
    assert "Irish Rover" not in client.get("/quizmaster/schedule").text.split("Nächste Quizabende")[1].split('id="plan-series"')[0]


def test_entering_results_fills_the_planned_night(client, db_session, setup):
    login(client, setup["qm"])
    tok = token(client)
    today = date.today()
    series(client, tok, setup["rover"], start_date=today.isoformat(), count="1", start_time="19:30")
    night = planned(db_session)[0]
    form = client.get(f"/quizmaster/results/new?league_id={setup['rover'].id}&venue=Irish%20Rover"
                      f"&event_date={today.isoformat()}")
    assert f'value="{today.isoformat()}"' in form.text
    results_token = re.search(r'name="csrf_token" value="([^"]+)"', form.text).group(1)
    response = client.post("/quizmaster/results/new", data={
        "csrf_token": results_token, "league_id": str(setup["rover"].id), "venue": "Irish Rover",
        "name": "Pub Quiz", "event_date": today.isoformat(), "quizmaster_name": "Anna",
        "team_name": ["Quizzly Bears", ""], "points": ["10", ""]}, follow_redirects=False)
    assert response.status_code == 303, response.text
    events = planned(db_session)
    assert [e.id for e in events] == [night.id]
    assert events[0].status == STATUS_PUBLISHED
    assert events[0].event_date.time() == time(19, 30)  # the planned time survives
    assert client.get(f"/leaderboard/nights/{night.id}").status_code == 200


def _feed_setup(db_session, setup):
    rover = setup["rover"]
    base = datetime.combine(date.today() + timedelta(days=7), time(19, 0))
    upcoming = Event(league_id=rover.id, name="Pub Quiz, Runde 1; Start", location="Irish Rover",
                     event_date=base, source="manual", status=STATUS_PLANNED)
    cancelled = Event(league_id=rover.id, name="Pub Quiz", location="Irish Rover",
                      event_date=base + timedelta(days=14), source="manual", status=STATUS_CANCELLED)
    draft = Event(league_id=rover.id, name="Secret draft", location="Irish Rover",
                  event_date=base - timedelta(days=14), source="manual", status="draft")
    played = Event(league_id=rover.id, name="Played night", location="Irish Rover",
                   event_date=base - timedelta(days=21), source="manual", status=STATUS_PUBLISHED,
                   quizmaster_name="Hidden Quizmaster")
    db_session.add_all([upcoming, cancelled, draft, played])
    team = Team(name="Quizzly Bears", league_id=rover.id)
    db_session.add(team)
    db_session.flush()
    db_session.add(EventResult(event_id=draft.id, team_id=team.id, points=5, rank=1))
    db_session.add(EventResult(event_id=played.id, team_id=team.id, points=5, rank=1))
    db_session.commit()
    return upcoming, cancelled, draft, played


def test_calendar_feed(client, db_session, setup):
    upcoming, cancelled, draft, played = _feed_setup(db_session, setup)
    response = client.get("/leagues/irish-rover/calendar.ics")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/calendar")
    body = response.text
    assert body.startswith("BEGIN:VCALENDAR\r\n")
    assert f"UID:night-{upcoming.id}@testserver" in body
    assert "SUMMARY:Pub Quiz\\, Runde 1\\; Start" in body
    assert "DTSTART;TZID=Europe/Berlin:" + upcoming.event_date.strftime("%Y%m%dT190000") in body
    assert f"UID:night-{cancelled.id}@testserver" in body and "STATUS:CANCELLED" in body
    assert "Abgesagt: Pub Quiz" in body
    assert f"UID:night-{played.id}@testserver" in body
    assert "Secret draft" not in body and "Hidden Quizmaster" not in body
    assert client.get("/leagues/old/calendar.ics").status_code == 404
    assert client.get("/leagues/nope/calendar.ics").status_code == 404


def test_public_json_and_embed_show_next_nights(client, db_session, setup):
    upcoming, cancelled, _, _ = _feed_setup(db_session, setup)
    data = client.get("/api/public/leagues/irish-rover/standings").json()
    assert data["next_nights"] == [{
        "date": upcoming.event_date.date().isoformat(), "time": "19:00",
        "start": data["next_nights"][0]["start"], "name": upcoming.name, "venue": "Irish Rover"}]
    assert data["next_nights"][0]["start"].startswith(upcoming.event_date.strftime("%Y-%m-%dT19:00:00+0"))
    assert data["calendar_url"].endswith("/leagues/irish-rover/calendar.ics")
    # Planned nights never show up as teams' nights.
    assert all(team["quiz_nights"] <= 1 for team in data["teams"])

    embed = client.get("/embed/leagues/irish-rover").text
    assert "Nächster Quizabend:" in embed
    assert upcoming.event_date.strftime("%d.%m.%Y") in embed
    assert cancelled.event_date.strftime("%d.%m.%Y") not in embed
    assert "/leagues/irish-rover/calendar.ics" in embed and "Kalender abonnieren" in embed


def test_webhook_adopts_the_planned_night(client, db_session, setup, monkeypatch):
    import json
    import time as clock

    from app.quiz_results import SECRET_ENV, compute_signature

    monkeypatch.setenv(SECRET_ENV, "s3cret")
    login(client, setup["qm"])
    series(client, token(client), setup["rover"], start_date=date.today().isoformat(), count="1")
    night = planned(db_session)[0]
    raw = json.dumps({
        "event_id": "q-1", "source": "quizarium", "league": "irish-rover", "venue": "Irish Rover",
        "name": "Pub Quiz", "date": f"{date.today().isoformat()}T19:00:00+01:00",
        "results": [{"team_name": "Quizzly Bears", "points": 10}],
    }).encode()
    ts = str(int(clock.time()))
    response = client.post("/api/v1/results", content=raw, headers={
        "Content-Type": "application/json", "X-LeagueLedger-Timestamp": ts,
        "X-LeagueLedger-Signature": compute_signature("s3cret", ts, raw)})
    assert response.status_code == 201, response.text
    assert response.json()["leagueledger_event_id"] == night.id
    events = planned(db_session)
    assert len(events) == 1 and events[0].status == STATUS_PUBLISHED


def test_far_future_dates_are_a_form_error(client, db_session, setup):
    login(client, setup["qm"])
    tok = token(client)
    for overrides in ({"start_date": "9999-12-31"}, {"until": "9999-12-31", "count": ""}):
        response = series(client, tok, setup["rover"], **overrides)
        assert response.status_code == 400
        assert "drei Jahre" in response.text
    assert planned(db_session) == []


def test_restore_of_a_past_night_is_refused(client, db_session, setup):
    night = Event(league_id=setup["rover"].id, name="Pub Quiz", location="Irish Rover", source="manual",
                  event_date=datetime.combine(date.today() - timedelta(days=2), time(19, 0)),
                  status=STATUS_CANCELLED)
    db_session.add(night)
    db_session.commit()
    login(client, setup["qm"])
    response = client.post(f"/quizmaster/schedule/{night.id}/restore", data={"csrf_token": token(client)})
    assert response.status_code == 409
    assert "Vergangenheit" in response.text
    db_session.refresh(night)
    assert night.status == STATUS_CANCELLED


def test_calendar_feed_uses_configured_base_url_and_versions(client, db_session, setup, monkeypatch):
    monkeypatch.setenv("LEAGUELEDGER_BASE_URL", "https://quiz.example.org")
    upcoming, cancelled, draft, played = _feed_setup(db_session, setup)
    body = client.get("/leagues/irish-rover/calendar.ics").text
    assert f"UID:night-{upcoming.id}@quiz.example.org" in body
    assert "testserver" not in body
    assert f"URL:https://quiz.example.org/leaderboard/nights/{played.id}" in body
    assert "LAST-MODIFIED:" in body and "DTSTAMP:" in body
    assert body.count("SEQUENCE:") == body.count("BEGIN:VEVENT") == 3
