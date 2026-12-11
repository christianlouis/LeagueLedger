#!/usr/bin/env python3
"""Setup wizard for a new pub (#220): permissions, derived step status, happy path, trial night."""
import io
import re
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.middleware.sessions import SessionMiddleware

from app.invitations import ROLE_QUIZMASTER, create_link
from app.models import (
    Base,
    Event,
    EventResult,
    League,
    LeagueChange,
    LeagueQuizmaster,
    Pub,
    PubPublican,
    Season,
    Team,
    User,
    VenueBrand,
)
from app.pub_setup import (
    STEP_BRAND,
    STEP_LEAGUE,
    STEP_QUIZMASTERS,
    STEP_SEASON,
    STEP_TRIAL,
    TrialNightError,
    can_setup_pub,
    create_trial_night,
    delete_trial_night,
    setup_status,
)
from app.quiz_results import STATUS_DRAFT, STATUS_PUBLISHED, find_quiz_night, is_trial_night, league_standings
from app.templates_config import templates
from app.views import pub_setup, quizmaster

APP_DIR = Path(__file__).resolve().parents[3] / "app"


@pytest.fixture()
def session_factory(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    monkeypatch.setitem(templates.env.globals, "is_quizmaster", lambda user_id: False)
    return sessionmaker(autocommit=False, autoflush=False, bind=engine)


@pytest.fixture()
def db(session_factory):
    session = session_factory()
    yield session
    session.close()


@pytest.fixture()
def world(db):
    admin = User(username="admin", email="admin@example.com", is_admin=True, is_active=True)
    ralf = User(username="ralf", email="ralf@example.com", is_active=True)
    neil = User(username="neil", email="neil@example.com", is_active=True)
    stranger = User(username="stranger", email="stranger@example.com", is_active=True)
    rover = Pub(name="Irish Rover", slug="irish-rover", is_active=True)
    other = Pub(name="Other Pub", slug="other-pub", is_active=True)
    db.add_all([admin, ralf, neil, stranger, rover, other])
    db.commit()
    db.add(PubPublican(pub_id=rover.id, user_id=ralf.id))
    db.add(PubPublican(pub_id=other.id, user_id=neil.id))
    db.commit()
    return {"admin": admin.id, "ralf": ralf.id, "neil": neil.id, "stranger": stranger.id,
            "rover": rover.id, "other": other.id}


@pytest.fixture()
def client(session_factory):
    def override_get_db():
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    app = FastAPI()
    app.add_middleware(SessionMiddleware, secret_key="test-secret")
    app.mount("/static", StaticFiles(directory=str(APP_DIR / "static")), name="static")
    app.include_router(pub_setup.router, prefix="/quizmaster/setup")
    app.include_router(quizmaster.router, prefix="/quizmaster")
    for module in (pub_setup, quizmaster):
        app.dependency_overrides[module.get_db] = override_get_db

    @app.get("/_test/login/{user_id}")
    async def _login(request: Request, user_id: int):
        request.session["user_id"] = user_id
        return {"ok": True}

    with TestClient(app, follow_redirects=False) as test_client:
        yield test_client


def login(client, user_id):
    assert client.get(f"/_test/login/{user_id}").status_code == 200


def csrf(client, url):
    page = client.get(url)
    assert page.status_code == 200, page.text
    return re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)


def make_league(db, pub_id, **extra):
    pub = db.get(Pub, pub_id)
    league = League(name=f"{pub.name} Quiz-Liga", slug=pub.slug, is_active=True, pub_id=pub.id, **extra)
    db.add(league)
    db.commit()
    return league


# --------------------------------------------------------------------------- #
# Permissions
# --------------------------------------------------------------------------- #

def test_anonymous_is_sent_to_login(client, world):
    response = client.get("/quizmaster/setup")
    assert response.status_code == 303 and response.headers["location"].startswith("/auth/login")
    assert client.get(f"/quizmaster/setup/{world['rover']}").status_code == 303


def test_non_publican_gets_403(client, world):
    login(client, world["stranger"])
    assert client.get("/quizmaster/setup").status_code == 403
    assert client.get(f"/quizmaster/setup/{world['rover']}").status_code == 403
    assert client.get("/quizmaster/setup/99999").status_code == 403


def test_publican_cannot_set_up_another_pub(client, db, world):
    login(client, world["ralf"])
    token = csrf(client, f"/quizmaster/setup/{world['rover']}")
    assert client.get(f"/quizmaster/setup/{world['other']}").status_code == 403
    response = client.post(f"/quizmaster/setup/{world['other']}/league",
                           data={"csrf_token": token, "name": "Hijack League", "placement_points": "5"})
    assert response.status_code == 403
    assert client.post(f"/quizmaster/setup/{world['other']}/season",
                       data={"csrf_token": token, "name": "S", "start_date": "2027-01-01",
                             "end_date": "2027-12-31"}).status_code == 403
    assert client.post(f"/quizmaster/setup/{world['other']}/trial", data={"csrf_token": token}).status_code == 403
    db.expire_all()
    assert db.query(League).count() == 0


def test_only_admins_create_pubs_and_name_publicans(client, db, world):
    login(client, world["ralf"])
    token = csrf(client, f"/quizmaster/setup/{world['rover']}")
    assert client.post("/quizmaster/setup/pub", data={"csrf_token": token, "name": "New Pub"}).status_code == 403
    assert client.post(f"/quizmaster/setup/{world['rover']}/publican",
                       data={"csrf_token": token, "identifier": "stranger"}).status_code == 403
    db.expire_all()
    assert db.query(Pub).count() == 2
    assert db.query(PubPublican).filter_by(user_id=world["stranger"]).count() == 0


def test_publican_with_one_pub_goes_straight_to_its_checklist(client, world):
    login(client, world["ralf"])
    response = client.get("/quizmaster/setup")
    assert response.status_code == 303
    assert response.headers["location"] == f"/quizmaster/setup/{world['rover']}"


def test_inactive_pub_is_closed_to_its_publican(client, db, world):
    db.get(Pub, world["rover"]).is_active = False
    db.commit()
    assert not can_setup_pub(db, db.get(User, world["ralf"]), db.get(Pub, world["rover"]))
    assert can_setup_pub(db, db.get(User, world["admin"]), db.get(Pub, world["rover"]))
    login(client, world["ralf"])
    assert client.get(f"/quizmaster/setup/{world['rover']}").status_code == 403


def test_csrf_is_required(client, db, world):
    login(client, world["ralf"])
    response = client.post(f"/quizmaster/setup/{world['rover']}/league",
                           data={"csrf_token": "wrong", "name": "Rover League", "placement_points": ""})
    assert response.status_code == 303
    db.expire_all()
    assert db.query(League).count() == 0


# --------------------------------------------------------------------------- #
# Status derivation
# --------------------------------------------------------------------------- #

def test_status_is_derived_from_existing_data(db, world):
    pub = db.get(Pub, world["rover"])
    status = setup_status(db, pub)
    assert status.league is None
    assert status.step(STEP_LEAGUE).done is False
    assert status.step(STEP_BRAND).blocked and status.step(STEP_SEASON).blocked
    assert status.next_step == STEP_LEAGUE
    assert (status.done_count, status.total) == (1, 4)

    league = make_league(db, pub.id)
    status = setup_status(db, pub)
    assert status.step(STEP_LEAGUE).done and not status.step(STEP_BRAND).blocked
    assert status.next_step == STEP_BRAND

    db.add(VenueBrand(league_id=league.id, venue="irish  rover", background_color="#123c30", accent_color="#f5c067"))
    # A season that is over does not count; a running one does.
    db.add(Season(league_id=league.id, name="Old", start_date=date(2020, 1, 1), end_date=date(2020, 12, 31)))
    db.commit()
    status = setup_status(db, pub)
    assert status.step(STEP_BRAND).done and not status.step(STEP_SEASON).done
    today = date.today()
    db.add(Season(league_id=league.id, name="Now", start_date=today, end_date=today + timedelta(days=90)))
    db.commit()
    status = setup_status(db, pub)
    assert status.complete and status.season.name == "Now"
    assert status.next_step == STEP_QUIZMASTERS  # first open optional step

    # A pending invitation counts as "invited"; so does a quizmaster grant.
    create_link(db, db.get(User, world["ralf"]), "Dirk", ROLE_QUIZMASTER, league_id=league.id, venue=pub.name)
    db.commit()
    status = setup_status(db, pub)
    assert status.step(STEP_QUIZMASTERS).done and status.invited_count == 1

    other = make_league(db, world["other"])
    db.add(LeagueQuizmaster(league_id=other.id, user_id=world["stranger"], venue="Other Pub"))
    db.commit()
    assert setup_status(db, pub).quizmaster_count == 0  # another pub's grants do not leak in


def test_brand_of_another_venue_does_not_count(db, world):
    pub = db.get(Pub, world["rover"])
    league = make_league(db, pub.id)
    db.add(VenueBrand(league_id=league.id, venue="Somewhere Else", background_color="#000000",
                      accent_color="#ffffff"))
    db.commit()
    assert not setup_status(db, pub).step(STEP_BRAND).done


# --------------------------------------------------------------------------- #
# Happy path
# --------------------------------------------------------------------------- #

def test_admin_creates_pub_and_publican_finishes_setup(client, db, world):
    login(client, world["admin"])
    token = csrf(client, "/quizmaster/setup")
    response = client.post("/quizmaster/setup/pub", data={
        "csrf_token": token, "name": "The  Crown", "city": "Bremen", "website": "", "publican": "STRANGER@example.com"})
    assert response.status_code == 303
    db.expire_all()
    crown = db.query(Pub).filter_by(name="The Crown").one()
    assert crown.slug == "the-crown"
    assert response.headers["location"] == f"/quizmaster/setup/{crown.id}"
    assert db.query(PubPublican).filter_by(pub_id=crown.id, user_id=world["stranger"]).count() == 1

    # The new publican continues on their own.
    client.cookies.clear()
    login(client, world["stranger"])
    url = f"/quizmaster/setup/{crown.id}"
    page = client.get(url + "?lang=en")
    assert page.status_code == 200 and "1 of 4 steps done" in page.text
    token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)

    response = client.post(f"{url}/league", data={"csrf_token": token, "name": "Crown Quiz League",
                                                  "placement_points": "12, 9, 7, 5"})
    assert response.status_code == 303 and response.headers["location"].endswith("#brand")
    db.expire_all()
    league = db.query(League).filter_by(pub_id=crown.id).one()
    assert league.slug == "crown-quiz-league" and league.placement_points == [12, 9, 7, 5]

    # Colours go through the venue page's form and come back to the wizard.
    response = client.post("/quizmaster/venue/brand", data={
        "csrf_token": token, "league_id": str(league.id), "venue": "The Crown",
        "background_color": "#112233", "accent_color": "#ffcc00", "next": f"{url}#season"},
        files={"logo": ("", io.BytesIO(b""), "application/octet-stream")})
    assert response.status_code == 303 and response.headers["location"] == f"{url}#season"
    # An outside "next" is ignored.
    response = client.post("/quizmaster/venue/brand", data={
        "csrf_token": token, "league_id": str(league.id), "venue": "The Crown",
        "background_color": "#112233", "accent_color": "#ffcc00", "next": "https://evil.example/"})
    assert response.headers["location"].startswith("/quizmaster/venue?")

    response = client.post(f"{url}/season", data={"csrf_token": token, "name": "Season 1",
                                                  "start_date": date.today().isoformat(),
                                                  "end_date": (date.today() + timedelta(days=300)).isoformat()})
    assert response.status_code == 303
    page = client.get(url + "?lang=en")
    assert "Ready to play" in page.text
    assert "/leagues/crown-quiz-league" in page.text
    assert "/checkin/poster?league_id=" in page.text
    db.expire_all()
    assert db.query(Season).filter_by(league_id=league.id).count() == 1


def test_season_validation_errors_are_shown(client, db, world):
    make_league(db, world["rover"])
    login(client, world["ralf"])
    url = f"/quizmaster/setup/{world['rover']}"
    token = csrf(client, url)
    response = client.post(f"{url}/season?lang=en", data={"csrf_token": token, "name": "Bad",
                                                          "start_date": "2027-12-31", "end_date": "2027-01-01"})
    assert response.status_code == 400
    assert "cannot end before it starts" in response.text


def test_invalid_points_and_taken_names_are_refused(client, db, world):
    db.add(League(name="Taken League", slug="taken-league", is_active=True))
    db.commit()
    login(client, world["ralf"])
    url = f"/quizmaster/setup/{world['rover']}"
    token = csrf(client, url)
    response = client.post(f"{url}/league", data={"csrf_token": token, "name": "Rover", "placement_points": "3, 5"})
    assert response.status_code == 400
    response = client.post(f"{url}/league", data={"csrf_token": token, "name": "taken league",
                                                  "placement_points": ""})
    assert response.status_code == 400
    db.expire_all()
    assert db.query(League).filter_by(pub_id=world["rover"]).count() == 0


def test_points_change_only_before_the_first_published_night(client, db, world):
    league = make_league(db, world["rover"])
    login(client, world["ralf"])
    url = f"/quizmaster/setup/{world['rover']}"
    token = csrf(client, url)
    assert client.post(f"{url}/league", data={"csrf_token": token, "placement_points": "3, 2, 1"}).status_code == 303
    db.expire_all()
    assert db.get(League, league.id).placement_points == [3, 2, 1]
    assert db.query(LeagueChange).filter_by(league_id=league.id).count() == 1

    team = Team(name="Quizzly Bears", league_id=league.id)
    db.add(team)
    event = Event(name="Quiz", league_id=league.id, location="Irish Rover", event_date=datetime(2027, 1, 7, 19),
                  source="manual", status=STATUS_PUBLISHED)
    db.add(event)
    db.flush()
    db.add(EventResult(event_id=event.id, team_id=team.id, points=30, rank=1))
    db.commit()
    client.post(f"{url}/league", data={"csrf_token": token, "placement_points": "10, 1"})
    db.expire_all()
    assert db.get(League, league.id).placement_points == [3, 2, 1]


# --------------------------------------------------------------------------- #
# Trial night
# --------------------------------------------------------------------------- #

def test_trial_night_never_counts_and_is_deleted_with_its_teams(client, db, world):
    league = make_league(db, world["rover"])
    real = Team(name="Real Team", league_id=league.id, created_at=datetime(2020, 1, 1))
    db.add(real)
    db.commit()
    login(client, world["ralf"])
    url = f"/quizmaster/setup/{world['rover']}"
    token = csrf(client, url)
    response = client.post(f"{url}/trial", data={"csrf_token": token})
    assert response.status_code == 303
    db.expire_all()
    trial = db.query(Event).filter_by(league_id=league.id).one()
    assert is_trial_night(trial) and trial.status == STATUS_DRAFT
    assert response.headers["location"] == f"/quizmaster/events/{trial.id}/edit"
    # a second click opens the same trial night
    client.post(f"{url}/trial", data={"csrf_token": token})
    db.expire_all()
    assert db.query(Event).filter_by(league_id=league.id).count() == 1

    edit = client.get(f"/quizmaster/events/{trial.id}/edit?lang=en")
    assert edit.status_code == 200 and "Trial night" in edit.text
    # "Publish" on a trial night keeps it a draft.
    response = client.post(f"/quizmaster/events/{trial.id}/edit", data={
        "csrf_token": token, "league_id": str(league.id), "venue": "Irish Rover", "name": "Probeabend",
        "event_date": date.today().isoformat(), "quizmaster_name": "Ralf", "confirm_new": "1",
        "team_name": ["Trial Owls", "Real Team"], "points": ["40", "30"], "action": "publish"})
    assert response.status_code == 303, response.text
    db.expire_all()
    trial = db.get(Event, trial.id)
    assert trial.status == STATUS_DRAFT and len(trial.results) == 2
    assert all(row["quiz_nights"] == 0 for row in league_standings(db, league.id))
    # Check-ins and the results form never pick the trial as tonight's night.
    assert find_quiz_night(db, league.id, "Irish Rover", date.today()) is None
    assert setup_status(db, db.get(Pub, world["rover"])).step(STEP_TRIAL).done

    trial_id = trial.id
    response = client.post(f"{url}/trial/{trial_id}/delete", data={"csrf_token": token})
    assert response.status_code == 303
    db.expire_all()
    assert db.get(Event, trial_id) is None
    names = {team.name for team in db.query(Team).filter_by(league_id=league.id)}
    assert names == {"Real Team"}  # the trial's own team went, the real one stayed


def test_only_trial_drafts_can_be_deleted(db, world):
    league = make_league(db, world["rover"])
    ralf = db.get(User, world["ralf"])
    real = Event(name="Quiz", league_id=league.id, location="Irish Rover", event_date=datetime(2027, 1, 7, 19),
                 source="manual", status=STATUS_DRAFT)
    db.add(real)
    db.commit()
    with pytest.raises(TrialNightError):
        delete_trial_night(db, real)
    trial = create_trial_night(db, league, "Irish Rover", ralf, "Probeabend")
    trial.status = STATUS_PUBLISHED  # e.g. changed by hand
    with pytest.raises(TrialNightError):
        delete_trial_night(db, trial)


def test_publican_cannot_delete_another_pubs_trial(client, db, world):
    other_league = make_league(db, world["other"])
    trial = create_trial_night(db, other_league, "Other Pub", db.get(User, world["neil"]), "Probeabend")
    db.commit()
    make_league(db, world["rover"])
    login(client, world["ralf"])
    url = f"/quizmaster/setup/{world['rover']}"
    token = csrf(client, url)
    # through the other pub: 403; through the own pub: the night is not in its league
    assert client.post(f"/quizmaster/setup/{world['other']}/trial/{trial.id}/delete",
                       data={"csrf_token": token}).status_code == 403
    assert client.post(f"{url}/trial/{trial.id}/delete", data={"csrf_token": token}).status_code == 303
    db.expire_all()
    assert db.get(Event, trial.id) is not None


def test_quizmaster_home_links_the_wizard_for_publicans(client, world):
    login(client, world["ralf"])
    page = client.get("/quizmaster/?lang=en")
    assert page.status_code == 200  # a publican without a league yet still gets the page
    assert 'href="/quizmaster/setup"' in page.text
    client.cookies.clear()
    login(client, world["stranger"])
    page = client.get("/quizmaster/")
    assert page.status_code == 403 and "/quizmaster/setup" not in page.text
