#!/usr/bin/env python3
"""Team card: check-in by answer-sheet code, merged sheet codes in the result
form and the signed team card data for the answer-sheet generator."""
import base64
import json
import re
import time
from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from itsdangerous import TimestampSigner
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.auth.middleware as auth_middleware
import app.db as app_db
from app import localtime, main, sheet_codes
from app.models import Base, Event, EventPlayer, EventResult, League, LeagueQuizmaster, SheetCheckin, User
from app.quiz_results import (
    SIGNATURE_HEADER,
    STATUS_PLANNED,
    TIMESTAMP_HEADER,
    ResultValidationError,
    compute_signature,
)
from app.templates_config import templates
from app.views import checkin as checkin_view
from app.views import quiz_results as quiz_results_view
from app.views import quizmaster as quizmaster_view
from app.views.quizmaster import merge_sheet_rows

ORIGIN = "http://testserver"
SECRET = "team-card-secret"


@pytest.fixture()
def factory(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    for module in (app_db, auth_middleware, checkin_view, quizmaster_view, quiz_results_view):
        monkeypatch.setattr(module, "SessionLocal", session_factory)
    monkeypatch.setitem(templates.env.globals, "is_quizmaster", lambda user_id: False)
    monkeypatch.setenv("LEAGUELEDGER_RESULTS_WEBHOOK_SECRET", SECRET)

    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    for dep in (app_db.get_db, checkin_view.get_db, quizmaster_view.get_db, quiz_results_view.get_db):
        main.app.dependency_overrides[dep] = override_get_db
    checkin_view.checkin_limiter.reset()
    yield session_factory
    main.app.dependency_overrides.clear()
    engine.dispose()


@pytest.fixture()
def client(factory):
    return TestClient(main.app, follow_redirects=False)


def login(client, user_id):
    payload = base64.b64encode(json.dumps({"user_id": user_id, "admin_csrf_token": "t"}).encode())
    client.cookies.clear()
    client.cookies.set("session", TimestampSigner(main.SECRET_KEY).sign(payload).decode())


def csrf_from(html):
    return re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)


@pytest.fixture()
def rover(factory):
    db = factory()
    league = League(name="Irish Rover Quiz League", slug="irish-rover", is_active=True, result_rounds=6)
    db.add(league)
    users = [User(username=name, email=f"{name}@example.com", is_active=True, is_verified=True)
             for name in ("ralf", "matin")]
    db.add_all(users)
    db.commit()
    db.add(LeagueQuizmaster(league_id=league.id, user_id=users[0].id, venue=None))
    db.commit()
    ids = {"league": league.id, "ralf": users[0].id, "matin": users[1].id}
    db.close()
    return ids


def card_url(league_id, day, code="PZX", venue="Irish Rover"):
    league = League(id=league_id, slug="irish-rover")
    return sheet_codes.checkin_path(league, venue, day, code)


def checkin(client, league_id, day, name, code="PZX", team_name=""):
    page = client.get(card_url(league_id, day, code))
    assert page.status_code == 200, page.text
    return client.post("/checkin/irish-rover/team", data={
        "csrf_token": csrf_from(page.text), "venue": "Irish Rover", "night": day.isoformat(), "code": code,
        "sig": sheet_codes.signature(league_id, "Irish Rover", day), "name": name, "team_name": team_name,
    }, headers={"Origin": ORIGIN})


# --- parsing and merging ---------------------------------------------------------

def test_parse_codes_accepts_common_separators():
    assert sheet_codes.parse_codes("htz, MGX") == ["HTZ", "MGX"]
    assert sheet_codes.parse_codes("HTZ+MGX HTZ") == ["HTZ", "MGX"]
    assert sheet_codes.parse_codes("") == []
    with pytest.raises(ResultValidationError):
        sheet_codes.parse_codes("PZX ÄÖÜ")


def row(name, rounds, codes="", points="", tiebreak="", players=""):
    return {"team_name": name, "rounds": rounds, "codes": codes, "points": points, "tiebreak": tiebreak,
            "players": players, "flags": []}


def test_rows_of_one_team_on_two_sheet_sets_are_merged_round_by_round():
    merged = merge_sheet_rows([
        row("Quizzly Bears", ["6", "7", "5", "", "", ""], codes="HTZ", points="18", players="Anna"),
        row("Other team", ["1", "1", "1", "1", "1", "1"]),
        row("quizzly bears", ["", "", "", "4", "8", "6"], codes="MGX", tiebreak="12", players="Ben"),
    ])
    assert [r["team_name"] for r in merged] == ["Quizzly Bears", "Other team"]
    bears = merged[0]
    assert bears["rounds"] == ["6", "7", "5", "4", "8", "6"]
    assert bears["codes"] == "HTZ MGX"
    assert bears["players"] == "Anna, Ben"
    assert bears["tiebreak"] == "12"
    assert bears["points"] == ""


def test_the_same_round_on_both_sheet_sets_is_a_conflict():
    with pytest.raises(ResultValidationError, match="round_conflict:Quizzly Bears \\(R2\\)"):
        merge_sheet_rows([row("Quizzly Bears", ["6", "7"], codes="HTZ"), row("Quizzly Bears", ["", "3"], codes="MGX")])


def test_rows_with_only_totals_are_not_merged():
    rows = [row("Bears", [], points="30"), row("Bears", [], points="12")]
    assert merge_sheet_rows(rows) == rows


# --- team card check-in ----------------------------------------------------------

def test_forged_or_unknown_team_card_links_are_refused(client, rover):
    today = localtime.local_today()
    good = card_url(rover["league"], today)
    assert client.get(good.replace("sig=", "sig=x")).status_code == 404
    other_night = sheet_codes.signature(rover["league"], "Irish Rover", today - timedelta(days=1))
    assert client.get(re.sub(r"sig=[^&]+", f"sig={other_night}", good)).status_code == 404
    assert client.get(good.replace("code=PZX", "code=%C3%84%C3%84")).status_code == 404


def test_team_card_is_valid_for_seven_days(client, rover):
    today = localtime.local_today()
    assert client.get(card_url(rover["league"], today - timedelta(days=7))).status_code == 200
    assert client.get(card_url(rover["league"], today - timedelta(days=8))).status_code == 410
    assert client.get(card_url(rover["league"], today + timedelta(days=1))).status_code == 400


def test_players_check_in_without_account_and_join_the_booked_team(client, factory, rover):
    today = localtime.local_today()
    assert checkin(client, rover["league"], today, "Anna M.", code="HTZ", team_name="Quizzly Bears").status_code == 200
    # A second browser: the replacement set of the same team.
    other = TestClient(main.app, follow_redirects=False)
    assert checkin(other, rover["league"], today, "Ben", code="MGX").status_code == 200
    third = TestClient(main.app, follow_redirects=False)
    assert checkin(third, rover["league"], today, "Carla", code="PZX").status_code == 200
    db = factory()
    event = db.query(Event).one()
    assert {(c.sheet_code, c.name) for c in db.query(SheetCheckin)} == {("HTZ", "Anna M."), ("MGX", "Ben"),
                                                                          ("PZX", "Carla")}
    assert db.query(EventPlayer).count() == 0
    event_id = event.id
    db.close()

    login(client, rover["ralf"])
    form = client.get(f"/quizmaster/results/new?league_id={rover['league']}")
    assert "Per Teamkarte eingecheckt" in form.text or "Checked in with the team card" in form.text
    assert "Anna M." in form.text
    response = client.post("/quizmaster/results/new", data={
        "csrf_token": csrf_from(form.text), "league_id": str(rover["league"]), "venue": "Irish Rover",
        "name": "Rover Quiz", "event_date": today.isoformat(), "quizmaster_name": "Christian",
        "team_name": ["Quizzly Bears", "Quizzly Bears", "Late Arrivals"],
        "sheet_codes": ["HTZ", "mgx", "PZX"],
        "players": ["", "", ""], "points": ["", "", ""], "tiebreak": ["", "", ""],
        "round_1": ["6", "", "2"], "round_2": ["7", "", "2"], "round_3": ["5", "", "2"],
        "round_4": ["", "4", "2"], "round_5": ["", "8", "2"], "round_6": ["", "6", "2"],
        "action": "publish",
    }, headers={"Origin": ORIGIN})
    assert response.status_code == 303, response.text
    db = factory()
    results = {r.team.name: r for r in db.query(EventResult).filter_by(event_id=event_id)}
    assert results["Quizzly Bears"].points == 36
    assert results["Quizzly Bears"].round_scores == [6, 7, 5, 4, 8, 6]
    assert results["Quizzly Bears"].sheet_codes == "HTZ MGX"
    players = {p.name: p.team.name for p in db.query(EventPlayer).filter_by(event_id=event_id)}
    assert players == {"Anna M.": "Quizzly Bears", "Ben": "Quizzly Bears", "Carla": "Late Arrivals"}
    db.close()
    # The edit form shows the codes again.
    assert 'value="HTZ MGX"' in client.get(f"/quizmaster/events/{event_id}/edit").text


def test_a_late_check_in_joins_a_team_that_is_already_booked(client, factory, rover):
    today = localtime.local_today()
    assert checkin(client, rover["league"], today, "Anna", code="HTZ").status_code == 200
    db = factory()
    event = db.query(Event).one()
    event_id = event.id
    db.close()
    login(client, rover["ralf"])
    form = client.get(f"/quizmaster/results/new?league_id={rover['league']}")
    client.post("/quizmaster/results/new", data={
        "csrf_token": csrf_from(form.text), "league_id": str(rover["league"]), "venue": "Irish Rover",
        "name": "Rover Quiz", "event_date": today.isoformat(), "quizmaster_name": "Christian",
        "team_name": ["Quizzly Bears"], "sheet_codes": ["HTZ"], "players": [""], "points": ["30"],
        "tiebreak": [""], "action": "publish",
        **{f"round_{n}": [""] for n in range(1, 7)},
    }, headers={"Origin": ORIGIN})
    # Next morning at home: the team card still works.
    other = TestClient(main.app, follow_redirects=False)
    assert checkin(other, rover["league"], today, "Ben", code="HTZ").status_code == 200
    db = factory()
    assert sorted(p.name for p in db.query(EventPlayer).filter_by(event_id=event_id)) == ["Anna", "Ben"]
    db.close()


def test_one_code_on_two_teams_is_refused(client, factory, rover):
    today = localtime.local_today()
    login(client, rover["ralf"])
    form = client.get(f"/quizmaster/results/new?league_id={rover['league']}")
    response = client.post("/quizmaster/results/new", data={
        "csrf_token": csrf_from(form.text), "league_id": str(rover["league"]), "venue": "Irish Rover",
        "name": "Rover Quiz", "event_date": today.isoformat(), "quizmaster_name": "Christian",
        "team_name": ["Bears", "Nerds"], "sheet_codes": ["HTZ", "htz"], "players": ["", ""],
        "points": ["30", "20"], "tiebreak": ["", ""], "action": "publish",
        **{f"round_{n}": ["", ""] for n in range(1, 7)},
    }, headers={"Origin": ORIGIN})
    assert response.status_code == 400
    assert "HTZ" in response.text


def test_logging_in_after_a_name_check_in_takes_it_over(client, factory, rover):
    today = localtime.local_today()
    assert checkin(client, rover["league"], today, "Matin K.", code="HTZ").status_code == 200
    login_cookie = client.cookies.get("session")
    assert login_cookie
    # Same browser session, now logged in as matin (keep the session's check-in id).
    payload = json.loads(base64.b64decode(TimestampSigner(main.SECRET_KEY).unsign(login_cookie)))
    payload["user_id"] = rover["matin"]
    client.cookies.clear()
    client.cookies.set("session", TimestampSigner(main.SECRET_KEY).sign(
        base64.b64encode(json.dumps(payload).encode())).decode())
    assert checkin(client, rover["league"], today, "", code="HTZ").status_code == 200
    db = factory()
    rows = db.query(SheetCheckin).all()
    assert [(r.name, r.user_id) for r in rows] == [("matin", rover["matin"])]
    db.close()


# --- team card data for the generator -------------------------------------------

def signed(body: bytes):
    timestamp = str(int(time.time()))
    return {TIMESTAMP_HEADER: timestamp, SIGNATURE_HEADER: compute_signature(SECRET, timestamp, body),
            "Content-Type": "application/json"}


def test_team_card_data_lists_next_nights_with_planned_quizmaster(client, factory, rover):
    db = factory()
    night = date(2027, 1, 7)
    for offset, quizmaster, venue in ((0, "Padraic", "Irish Rover"), (7, "Quiztian", "Irish Rover"),
                                      (14, None, "irish rover "), (10, "Someone", "Elsewhere")):
        db.add(Event(league_id=rover["league"], name="Quiz", location=venue, status=STATUS_PLANNED,
                     event_date=datetime.combine(night + timedelta(days=offset), datetime.min.time())
                     + timedelta(hours=19), quizmaster_name=quizmaster))
    db.commit()
    db.close()
    body = json.dumps({"league": "irish-rover", "venue": "Irish Rover", "date": "2027-01-07"}).encode()
    assert client.post("/api/v1/team-card", content=body).status_code == 401
    response = client.post("/api/v1/team-card", content=body, headers=signed(body))
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["checkin_url"].endswith("&code=")
    assert "/checkin/irish-rover/team?" in data["checkin_url"]
    assert data["valid_until"] == "2027-01-14"
    assert data["league_url"].endswith("/leagues/irish-rover")
    assert data["schedule"] == [
        {"date": "2027-01-14", "time": "19:00", "quizmaster": "Quiztian"},
        {"date": "2027-01-21", "time": "19:00", "quizmaster": None},
    ]
    unknown = json.dumps({"league": "nope", "venue": "Irish Rover", "date": "2027-01-07"}).encode()
    assert client.post("/api/v1/team-card", content=unknown, headers=signed(unknown)).status_code == 422


# --- review fixes: namesakes, shared phones, typed rows, scope --------------------

def test_a_namesake_on_another_phone_cannot_move_a_check_in(client, factory, rover):
    today = localtime.local_today()
    assert checkin(client, rover["league"], today, "Ben", code="HTZ").status_code == 200
    # Same phone may correct its own code.
    assert checkin(client, rover["league"], today, "Ben", code="MGX").status_code == 200
    other = TestClient(main.app, follow_redirects=False)
    response = checkin(other, rover["league"], today, "ben", code="PZX")
    assert response.status_code == 400
    db = factory()
    assert [(c.name, c.sheet_code) for c in db.query(SheetCheckin)] == [("Ben", "MGX")]
    db.close()


def test_logging_in_on_a_shared_phone_does_not_take_over_a_team_mate(client, factory, rover):
    today = localtime.local_today()
    assert checkin(client, rover["league"], today, "Ben", code="HTZ").status_code == 200
    payload = json.loads(base64.b64decode(TimestampSigner(main.SECRET_KEY).unsign(client.cookies.get("session"))))
    payload["user_id"] = rover["matin"]
    client.cookies.clear()
    client.cookies.set("session", TimestampSigner(main.SECRET_KEY).sign(
        base64.b64encode(json.dumps(payload).encode())).decode())
    assert checkin(client, rover["league"], today, "", code="HTZ").status_code == 200
    db = factory()
    assert sorted((c.name, c.user_id) for c in db.query(SheetCheckin)) == [("Ben", None), ("matin", rover["matin"])]
    db.close()


def test_a_name_typed_by_the_quizmaster_is_never_taken_over(client, factory, rover):
    today = localtime.local_today()
    login(client, rover["ralf"])
    form = client.get(f"/quizmaster/results/new?league_id={rover['league']}")
    response = client.post("/quizmaster/results/new", data={
        "csrf_token": csrf_from(form.text), "league_id": str(rover["league"]), "venue": "Irish Rover",
        "name": "Rover Quiz", "event_date": today.isoformat(), "quizmaster_name": "Christian",
        "team_name": ["Bears", "Nerds"], "sheet_codes": ["HTZ", "MGX"], "players": ["Anna", ""],
        "points": ["30", "20"], "tiebreak": ["", ""], "action": "publish",
        **{f"round_{n}": ["", ""] for n in range(1, 7)},
    }, headers={"Origin": ORIGIN})
    assert response.status_code in (200, 303), response.text
    stranger = TestClient(main.app, follow_redirects=False)
    assert checkin(stranger, rover["league"], today, "Anna", code="MGX").status_code == 200
    db = factory()
    anna = db.query(EventPlayer).filter_by(name_key="anna").one()
    bears = db.query(EventResult).filter_by(sheet_codes="HTZ").one()
    assert (anna.team_id, anna.source) == (bears.team_id, "manual")
    db.close()


def test_no_team_card_outside_the_league_season(client, factory, rover):
    from app.models import Season
    db = factory()
    db.add(Season(league_id=rover["league"], name="Rover League 2027",
                  start_date=date(2027, 1, 1), end_date=date(2027, 12, 31)))
    db.commit()
    db.close()
    december = json.dumps({"league": "irish-rover", "venue": "Irish Rover", "date": "2026-12-17"}).encode()
    response = client.post("/api/v1/team-card", content=december, headers=signed(december))
    assert response.status_code == 409
    january = json.dumps({"league": "irish-rover", "venue": "Irish Rover", "date": "2027-01-14"}).encode()
    assert client.post("/api/v1/team-card", content=january, headers=signed(january)).status_code == 200
