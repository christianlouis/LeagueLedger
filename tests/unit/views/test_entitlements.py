#!/usr/bin/env python3
"""Pub subscription entitlements from KaufDeinQuiz (issue #221)."""
import json
import re
import time
from datetime import date, datetime, timedelta
from datetime import time as clock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.entitlements import SECRET_ENV
from app.models import Event, League, LeagueQuizmaster, Pub, Team, User
from app.pubs import LeagueFrozenError
from app.quiz_results import SECRET_ENV as RESULTS_SECRET_ENV
from app.quiz_results import compute_signature, find_or_create_quiz_night
from app.schedule import ScheduleError, plan_series
from app.views import entitlements as entitlements_view

SECRET = "entitlement-secret"
REF = "kdq-0123456789abcdef01234567"


@pytest.fixture(autouse=True)
def secrets(monkeypatch):
    monkeypatch.setenv(SECRET_ENV, SECRET)
    monkeypatch.setenv(RESULTS_SECRET_ENV, "results-secret")


@pytest.fixture()
def api(session_factory):
    app = FastAPI()
    app.include_router(entitlements_view.router, prefix="/api")

    def _get_db():
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[entitlements_view.get_db] = _get_db
    return TestClient(app)


def body(**overrides):
    data = {
        "event_id": "quizarium-ent-1",
        "source": "quizarium",
        "subscription_ref": REF,
        "plan": "subscription",
        "status": "active",
        "pub": {"name": "The Crown", "city": "Lüneburg", "website": "https://crown.example"},
        "issued_at": "2026-12-11T10:00:00+01:00",
    }
    data.update(overrides)
    return data


def send(api, data, secret=SECRET, path="/api/v1/entitlements"):
    raw = json.dumps(data).encode()
    ts = str(int(time.time()))
    return api.post(path, content=raw, headers={
        "Content-Type": "application/json",
        "X-LeagueLedger-Timestamp": ts,
        "X-LeagueLedger-Signature": compute_signature(secret, ts, raw),
    })


def test_active_entitlement_creates_pub_and_house_league(api, db_session):
    response = send(api, body())
    assert response.status_code == 201, response.text
    data = response.json()
    assert data == {"status": "created", "plan_status": "active", "pub": {"slug": "the-crown"},
                    "league": {"slug": "the-crown"}}
    pub = db_session.query(Pub).one()
    assert (pub.name, pub.city, pub.website, pub.plan, pub.plan_status) == (
        "The Crown", "Lüneburg", "https://crown.example", "subscription", "active")
    league = db_session.query(League).one()
    assert league.pub_id == pub.id and league.name == "The Crown Quiz-Liga" and league.is_active


def test_redelivery_is_duplicate_and_older_is_stale(api, db_session):
    assert send(api, body()).status_code == 201
    again = send(api, body())
    assert again.status_code == 200 and again.json()["status"] == "duplicate"
    older = send(api, body(event_id="quizarium-ent-0", status="frozen", issued_at="2026-12-10T10:00:00+01:00"))
    assert older.json()["status"] == "stale"
    db_session.expire_all()
    assert db_session.query(Pub).one().plan_status == "active"
    assert db_session.query(League).count() == 1


def test_frozen_keeps_everything_and_reactivation_unfreezes(api, db_session):
    send(api, body())
    frozen = send(api, body(event_id="quizarium-ent-2", status="frozen", issued_at="2026-12-12T10:00:00+01:00"))
    assert frozen.status_code == 200 and frozen.json()["status"] == "updated"
    assert frozen.json()["plan_status"] == "frozen"
    db_session.expire_all()
    assert db_session.query(Pub).one().plan_status == "frozen"
    assert db_session.query(League).count() == 1  # nothing deleted
    active = send(api, body(event_id="quizarium-ent-3", issued_at="2026-12-13T10:00:00+01:00",
                            pub={"name": "Renamed In Shop", "city": "Hamburg"}))
    assert active.json()["plan_status"] == "active"
    db_session.expire_all()
    pub = db_session.query(Pub).one()
    assert pub.name == "The Crown"  # the venue name of existing nights stays
    assert pub.city == "Hamburg"


def test_frozen_for_an_unknown_subscription_creates_nothing(api, db_session):
    response = send(api, body(status="frozen"))
    assert response.status_code == 200
    assert response.json() == {"status": "stale", "plan_status": "frozen", "pub": None, "league": None}
    assert db_session.query(Pub).count() == 0


def test_name_taken_without_ref_is_a_conflict(api, db_session):
    db_session.add(Pub(name="The Crown", slug="crown"))
    db_session.commit()
    response = send(api, body())
    assert response.status_code == 409
    assert response.json() == {"status": "conflict", "reason": "pub_name_taken"}
    assert db_session.query(League).count() == 0


def test_slug_and_league_name_clashes_get_a_suffix(api, db_session):
    db_session.add(League(name="The Crown Quiz-Liga", slug="the-crown", is_active=True))
    db_session.commit()
    data = send(api, body()).json()
    assert data["pub"]["slug"] == "the-crown"
    assert data["league"]["slug"] == "the-crown-2"
    assert db_session.query(League).filter(League.slug == "the-crown-2").one().name == "The Crown Quiz-Liga 2"


def test_signature_and_payload_checks(api, monkeypatch):
    assert send(api, body(), secret="wrong").status_code == 401
    assert send(api, body(status="cancelled")).status_code == 422
    assert send(api, body(subscription_ref="short")).status_code == 422
    monkeypatch.delenv(SECRET_ENV)
    # Falls back to the results webhook secret.
    assert send(api, body(), secret="results-secret").status_code == 201
    monkeypatch.delenv(RESULTS_SECRET_ENV)
    assert send(api, body()).status_code == 503


# --- frozen pubs: no new nights ---------------------------------------------

@pytest.fixture()
def frozen(db_session):
    pub = Pub(name="Irish Rover", slug="irish-rover-pub", plan="subscription", plan_status="frozen",
              subscription_ref=REF)
    db_session.add(pub)
    db_session.flush()
    league = League(name="Irish Rover", slug="irish-rover", is_active=True, pub_id=pub.id)
    qm = User(username="anna", email="anna@example.com", first_name="Anna")
    db_session.add_all([league, qm])
    db_session.commit()
    db_session.add(LeagueQuizmaster(league_id=league.id, user_id=qm.id, venue="Irish Rover"))
    db_session.add(Team(name="Quizzly Bears", league_id=league.id))
    db_session.commit()
    return {"pub": pub, "league": league, "qm": qm}


def results_payload(**overrides):
    data = {"event_id": "quiz-1", "source": "quizarium", "league": "irish-rover", "venue": "Irish Rover",
            "name": "Pub Quiz", "date": "2026-12-17T20:00:00+01:00", "results": [{"team_name": "A", "points": 3}]}
    data.update(overrides)
    return data


def test_results_webhook_refuses_new_nights_but_updates_existing(client, db_session, frozen):
    db_session.add(Event(league_id=frozen["league"].id, name="Old", location="Irish Rover",
                         event_date=datetime(2026, 12, 3, 20), source="quizarium", external_id="quiz-old"))
    db_session.commit()
    new = send(client, results_payload(), secret="results-secret", path="/api/v1/results")
    assert new.status_code == 403 and new.json()["status"] == "frozen"
    update = send(client, results_payload(event_id="quiz-old"), secret="results-secret", path="/api/v1/results")
    assert update.status_code == 200, update.text
    assert db_session.query(Event).count() == 1


def test_season_plan_and_checkin_nights_blocked(db_session, frozen):
    with pytest.raises(ScheduleError, match="frozen"):
        plan_series(db_session, frozen["league"], "Irish Rover", [date.today() + timedelta(days=7)],
                    clock(19, 0), "Pub Quiz")
    with pytest.raises(LeagueFrozenError):
        find_or_create_quiz_night(db_session, frozen["league"], "Irish Rover", date.today())
    frozen["pub"].plan_status = "active"
    db_session.commit()
    assert isinstance(find_or_create_quiz_night(db_session, frozen["league"], "Irish Rover", date.today()), Event)


def test_quizmaster_form_refuses_and_home_shows_notice(client, db_session, frozen):
    client.get(f"/_test/login/{frozen['qm'].id}")
    page = client.get("/quizmaster/")
    assert "subscription ended" in page.text or "Abo" in page.text
    form = client.get("/quizmaster/results/new")
    token = re.search(r'name="csrf_token" value="([^"]+)"', form.text).group(1)
    response = client.post("/quizmaster/results/new", data={
        "csrf_token": token, "league_id": str(frozen["league"].id), "venue": "Irish Rover", "name": "Pub Quiz",
        "event_date": date.today().isoformat(), "quizmaster_name": "Anna",
        "team_name": ["Quizzly Bears"], "points": ["10"], "confirm_new": "1",
    }, follow_redirects=False)
    assert response.status_code == 403
    assert db_session.query(Event).count() == 0


def test_new_house_league_uses_kiss_top5_points(api, db_session):
    assert send(api, body()).status_code == 201
    assert db_session.query(League).one().placement_points == [25, 20, 15, 10, 5, 0]


def _admin(db_session):
    admin = User(username="kdq-admin", email="admin@example.test", is_admin=True, is_active=True)
    db_session.add(admin)
    db_session.commit()
    return admin


def test_subscriber_is_invited_once_as_publican(api, db_session, monkeypatch):
    from app.models import Invitation
    from app.views import invitations as inv_view
    mails = []

    async def fake_send(db, invitation, token, inviter, background_tasks):
        mails.append((invitation.email, invitation.role, inviter.username))

    monkeypatch.setattr(inv_view, "_send_mail", fake_send)
    _admin(db_session)
    assert send(api, body(contact_email="Wirt@Crown.example", language="en")).status_code == 201
    pub = db_session.query(Pub).one()
    invitation = db_session.query(Invitation).one()
    assert (invitation.email, invitation.role, invitation.pub_id, invitation.language) == (
        "wirt@crown.example", "pub_publican", pub.id, "en")
    assert mails == [("wirt@crown.example", "pub_publican", "kdq-admin")]
    # A later update (new city) does not invite again while the invitation is open.
    again = send(api, body(event_id="quizarium-ent-2", issued_at="2026-12-12T10:00:00+01:00",
                           pub={"name": "The Crown", "city": "Hamburg"}, contact_email="wirt@crown.example"))
    assert again.json()["status"] == "updated"
    assert db_session.query(Invitation).count() == 1 and len(mails) == 1


def test_no_invite_without_address_or_admin(api, db_session, monkeypatch):
    from app.models import Invitation
    assert send(api, body(contact_email="wirt@crown.example")).status_code == 201  # no admin yet
    assert db_session.query(Invitation).count() == 0
    _admin(db_session)
    frozen = send(api, body(event_id="quizarium-ent-3", status="frozen", issued_at="2026-12-12T10:00:00+01:00",
                            contact_email="wirt@crown.example"))
    assert frozen.json()["status"] == "updated"
    assert db_session.query(Invitation).count() == 0, "frozen pubs get no invitation"
