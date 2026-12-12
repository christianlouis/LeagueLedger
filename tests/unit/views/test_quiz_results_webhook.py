#!/usr/bin/env python3
import json
import time

import pytest

from app.models import Event, EventResult, League, Team, User
from app.quiz_results import SECRET_ENV, compute_signature

SECRET = "s3cret-for-tests"


@pytest.fixture(autouse=True)
def webhook_secret(monkeypatch):
    monkeypatch.setenv(SECRET_ENV, SECRET)


@pytest.fixture()
def rover(db_session):
    league = League(name="Irish Rover", slug="irish-rover", is_active=True)
    db_session.add(league)
    db_session.commit()
    return league


def payload(**overrides):
    body = {
        "event_id": "quiz-2026-11-27",
        "source": "quizarium",
        "league": "irish-rover",
        "venue": "Irish Rover",
        "name": "Pub Quiz #12",
        "date": "2026-11-27T20:00:00+01:00",
        "quizmaster": {"name": "Christian", "email": "qm@example.com"},
        "results": [
            {"team_name": "Quizzly Bears", "rank": 1, "points": 10, "score": 48.5},
            {"team_name": "Trivia Newton John", "rank": 2, "points": 8, "score": 45},
            {"team_name": "Les Quizerables", "points": 6},
        ],
    }
    body.update(overrides)
    return body


def post(client, body, secret=SECRET, timestamp=None, raw=None):
    raw = raw if raw is not None else json.dumps(body).encode()
    ts = str(int(timestamp if timestamp is not None else time.time()))
    return client.post(
        "/api/v1/results",
        content=raw,
        headers={
            "Content-Type": "application/json",
            "X-LeagueLedger-Timestamp": ts,
            "X-LeagueLedger-Signature": compute_signature(secret, ts, raw),
        },
    )


def test_valid_delivery_books_results(client, db_session, rover):
    db_session.add(User(username="qm", email="qm@example.com"))
    db_session.commit()

    response = post(client, payload())

    assert response.status_code == 201, response.text
    data = response.json()
    assert data["status"] == "created"
    assert [r["team_name"] for r in data["results"]] == ["Quizzly Bears", "Trivia Newton John", "Les Quizerables"]
    assert data["results"][2]["rank"] == 3  # derived from points
    assert [r["league_points"] for r in data["results"]] == [10, 8, 6]  # default placement table

    event = db_session.query(Event).one()
    assert event.league_id == rover.id
    assert event.location == "Irish Rover"
    assert event.source == "quizarium"
    assert event.quizmaster_name == "Christian"
    assert event.quizmaster.email == "qm@example.com"
    assert event.event_date.hour == 20
    assert db_session.query(Team).filter(Team.league_id == rover.id).count() == 3
    assert {r.source for r in db_session.query(EventResult)} == {"quizarium"}


def test_redelivery_is_idempotent(client, db_session, rover):
    assert post(client, payload()).status_code == 201
    second = post(client, payload())

    assert second.status_code == 200
    assert second.json()["status"] == "duplicate"
    assert db_session.query(Event).count() == 1
    assert db_session.query(EventResult).count() == 3


def test_changed_payload_for_same_event_replaces_results(client, db_session, rover):
    post(client, payload())
    corrected = payload(results=[{"team_name": "Quizzly Bears", "rank": 1, "points": 12}])

    response = post(client, corrected)

    assert response.status_code == 200
    assert response.json()["status"] == "updated"
    results = db_session.query(EventResult).all()
    assert [(r.team.name, r.points) for r in results] == [("Quizzly Bears", 12)]


def test_existing_team_matched_case_insensitively(client, db_session, rover):
    db_session.add(Team(name="Quizzly Bears", league_id=rover.id))
    db_session.commit()

    post(client, payload(results=[{"team_name": "quizzly bears", "points": 3}]))

    assert db_session.query(Team).count() == 1


@pytest.mark.parametrize(
    "kwargs, code",
    [
        ({"secret": "wrong"}, "invalid_signature"),
        ({"timestamp": time.time() - 3600}, "stale_timestamp"),
    ],
)
def test_bad_signature_rejected(client, db_session, rover, kwargs, code):
    response = post(client, payload(), **kwargs)

    assert response.status_code == 401
    assert response.json()["error"] == code
    assert db_session.query(Event).count() == 0


def test_missing_signature_rejected(client, rover):
    response = client.post("/api/v1/results", json=payload())
    assert response.status_code == 401
    assert response.json()["error"] == "missing_signature"


def test_tampered_body_rejected(client, rover):
    raw = json.dumps(payload()).encode()
    ts = str(int(time.time()))
    response = client.post(
        "/api/v1/results",
        content=raw.replace(b'"points": 10', b'"points": 99'),
        headers={"X-LeagueLedger-Timestamp": ts,
                 "X-LeagueLedger-Signature": compute_signature(SECRET, ts, raw)},
    )
    assert response.status_code == 401


def test_disabled_without_secret(client, monkeypatch, rover):
    monkeypatch.delenv(SECRET_ENV)
    assert post(client, payload()).status_code == 503


def test_secret_rotation_accepts_any_configured_secret(client, monkeypatch, rover):
    monkeypatch.setenv(SECRET_ENV, f"new-secret, {SECRET}")
    assert post(client, payload()).status_code == 201


def test_unknown_league_rejected(client, rover):
    response = post(client, payload(league="nope"))
    assert response.status_code == 422
    assert response.json()["error"] == "unknown_league"


def test_invalid_payload_rejected(client, rover):
    response = post(client, payload(results=[{"team_name": "A", "points": -1}]))
    assert response.status_code == 422
    assert response.json()["error"] == "invalid_payload"


def test_duplicate_team_rejected_without_side_effects(client, db_session, rover):
    response = post(client, payload(results=[{"team_name": "A", "points": 1}, {"team_name": "a", "points": 2}]))
    assert response.status_code == 422
    assert db_session.query(Event).count() == 0


def test_event_id_cannot_move_to_other_league(client, db_session, rover):
    db_session.add(League(name="Other", slug="other", is_active=True))
    db_session.commit()
    post(client, payload())

    response = post(client, payload(league="other", name="changed"))
    assert response.status_code == 409


def test_team_id_from_other_league_rejected(client, db_session, rover):
    other = League(name="Other", slug="other", is_active=True)
    db_session.add(other)
    db_session.commit()
    foreign = Team(name="Foreign", league_id=other.id)
    db_session.add(foreign)
    db_session.commit()

    response = post(client, payload(results=[{"team_id": foreign.id, "points": 5}]))
    assert response.status_code == 422
    assert response.json()["error"] == "invalid_results"


def test_manual_source_is_reserved(client, rover):
    assert post(client, payload(source="manual")).status_code == 422


def test_leaderboard_shows_combined_results(client, db_session, rover):
    post(client, payload())
    post(client, payload(event_id="manual-like-2", quizmaster={"name": "Anna"},
                         results=[{"team_name": "Les Quizerables", "points": 10}]))

    page = client.get(f"/leaderboard/?league_id={rover.id}&lang=en")

    assert page.status_code == 200
    text = page.text
    table = text[text.index("<tbody"):]
    # Les Quizerables: 3rd (6) + 1st (10) = 16 league points > Bears 10 > Newton 8
    assert table.index("Les Quizerables") < table.index("Quizzly Bears") < table.index("Trivia Newton John")
    assert "League points" in text and "Quiz points" in text and "Wins" in text
    assert "Recent quiz nights" in text and "Anna" in text and "Christian" in text
    assert "Liga-Bestenliste" in client.get(f"/leaderboard/?league_id={rover.id}&lang=de").text


def test_sent_rank_is_ignored_and_ties_share_placement(client, db_session, rover):
    response = post(client, payload(results=[
        {"team_name": "A", "rank": 1, "points": 40},
        {"team_name": "B", "rank": 2, "points": 40},
        {"team_name": "C", "rank": 3, "points": 30},
    ]))

    assert response.status_code == 201, response.text
    rows = [(r["team_name"], r["rank"], r["league_points"]) for r in response.json()["results"]]
    assert sorted(rows) == [("A", 1, 10), ("B", 1, 10), ("C", 3, 6)]


def test_publishing_schedules_the_night_push_once(client, db_session, rover, monkeypatch):
    """#181: a newly published night triggers the opt-in push, a re-delivery does not."""
    from app import web_push

    calls = []
    monkeypatch.setattr(web_push, "schedule_night_published", lambda event_id: calls.append(event_id))
    assert post(client, payload()).status_code == 201
    event_id = db_session.query(Event).one().id
    assert calls == [event_id]
    assert post(client, payload(name="Pub Quiz #12 (corrected)")).status_code == 200
    assert calls == [event_id]
