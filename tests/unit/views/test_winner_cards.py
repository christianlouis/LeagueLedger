#!/usr/bin/env python3
"""Winner cards (#261): one QR code per prize, first scan binds, later scans join."""
import base64
import json
import re
from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient
from itsdangerous import TimestampSigner
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.auth.middleware as auth_middleware
import app.db as app_db
from app import main, winner_cards
from app.badges import team_badges
from app.models import (
    Base,
    Event,
    EventPlayer,
    League,
    LeagueQuizmaster,
    QRCode,
    QRRedemption,
    Team,
    TeamAchievement,
    TeamMembership,
    User,
)
from app.quiz_results import ResultRow, replace_results
from app.redemptions import team_points
from app.templates_config import templates
from app.views import quizmaster as quizmaster_view
from app.views import redeem as redeem_view
from app.views import schedule as schedule_view

ORIGIN = "http://testserver"


@pytest.fixture()
def factory(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    for module in (app_db, auth_middleware, redeem_view, quizmaster_view, schedule_view):
        monkeypatch.setattr(module, "SessionLocal", session_factory)
    monkeypatch.setitem(templates.env.globals, "is_quizmaster", lambda user_id: False)

    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    for dep in (app_db.get_db, redeem_view.get_db, quizmaster_view.get_db, schedule_view.get_db):
        main.app.dependency_overrides[dep] = override_get_db
    redeem_view.lookup_limiter.reset()
    redeem_view.redeem_limiter.reset()
    yield session_factory
    main.app.dependency_overrides.clear()
    engine.dispose()


@pytest.fixture()
def client(factory):
    return TestClient(main.app, follow_redirects=False)


def login(client, user_id):
    payload = base64.b64encode(json.dumps({"user_id": user_id}).encode())
    client.cookies.set("session", TimestampSigner(main.SECRET_KEY).sign(payload).decode())


@pytest.fixture()
def rover(factory):
    """A league with tonight's results: Quizzly Bears (matin) 1st, Neil's Nerds 2nd."""
    db = factory()
    league = League(name="Irish Rover Quiz League", slug="irish-rover", is_active=True)
    other = League(name="Other League", slug="other", is_active=True)
    db.add_all([league, other])
    db.commit()
    users = [User(username=name, email=f"{name}@example.com", is_active=True, is_verified=True)
             for name in ("matin", "ralf", "neil", "zoe", "amy", "olga")]
    db.add_all(users)
    db.commit()
    ids = {u.username: u.id for u in users}
    db.add(LeagueQuizmaster(league_id=league.id, user_id=ids["ralf"], venue=None))
    db.add(LeagueQuizmaster(league_id=other.id, user_id=ids["olga"], venue=None))
    today = datetime.combine(date.today(), datetime.min.time())
    event = Event(league_id=league.id, name="Quiz", location="Irish Rover", event_date=today, source="manual",
                  quizmaster_id=ids["ralf"])
    db.add(event)
    db.flush()
    replace_results(db, event, league, [
        ResultRow("Quizzly Bears", 50, players=["matin"]),
        ResultRow("Neil's Nerds", 40),
    ])
    foreign = Team(name="Foreigners", league_id=other.id, is_active=True)
    db.add(foreign)
    db.commit()
    ids.update({"league": league.id, "other": other.id, "event": event.id, "foreign": foreign.id})
    db.close()
    return ids


def make_cards(factory, event_id):
    db = factory()
    cards = {card.prize: card.code for card in winner_cards.ensure_winner_cards(db, db.get(Event, event_id))}
    db.close()
    return cards


def scan(client, code, **data):
    return client.post(f"/redeem/apply/{code}", data=data, headers={"Origin": ORIGIN})


def csrf_from(html):
    return re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)


# --- printing ---------------------------------------------------------------------------

def test_quizmaster_prints_cards_as_pdf_idempotently(client, factory, rover):
    login(client, rover["ralf"])
    page = client.get("/quizmaster/")
    assert page.status_code == 200
    assert "Gewinnerkarten drucken" in page.text
    url = f"/quizmaster/events/{rover['event']}/winner-cards"
    assert url in page.text
    token = csrf_from(page.text)

    response = client.post(url, data={"csrf_token": token}, headers={"Origin": ORIGIN})
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert response.content.startswith(b"%PDF")
    db = factory()
    first = {card.prize: (card.code, card.points, card.max_uses, card.achievement_name)
             for card in db.query(QRCode).filter_by(event_id=rover["event"]).all()}
    db.close()
    assert set(first) == {"first", "second", "third", "estimate"}
    assert all(points == 0 for _, points, _, _ in first.values())
    assert first["estimate"][3] == "Won the estimate question"
    assert first["first"][2] == winner_cards.CARD_MAX_USES

    again = client.post(url, data={"csrf_token": token}, headers={"Origin": ORIGIN})
    assert again.status_code == 200
    db = factory()
    assert db.query(QRCode).filter_by(event_id=rover["event"]).count() == 4
    assert {card.prize: card.code for card in db.query(QRCode).filter_by(event_id=rover["event"])} == \
        {prize: values[0] for prize, values in first.items()}
    db.close()


def test_printing_needs_rights_for_that_night_and_a_form_token(client, factory, rover):
    url = f"/quizmaster/events/{rover['event']}/winner-cards"
    login(client, rover["olga"])  # quizmaster of another league
    token = "any"  # rights are checked before the form token
    assert client.post(url, data={"csrf_token": token}, headers={"Origin": ORIGIN}).status_code == 403
    login(client, rover["neil"])  # player
    assert client.post(url, data={"csrf_token": token}, headers={"Origin": ORIGIN}).status_code == 403
    login(client, rover["ralf"])
    assert client.post(url, data={"csrf_token": "forged"}, headers={"Origin": ORIGIN}).status_code == 403
    db = factory()
    assert db.query(QRCode).count() == 0
    db.close()


def test_pdf_has_one_sheet_per_prize():
    from types import SimpleNamespace

    from app.share_image import Brand

    event = SimpleNamespace(league=SimpleNamespace(name="Irish Rover Quiz League"), location="Irish Rover",
                            name="Quiz", event_date=datetime(2026, 12, 10))
    cards = [SimpleNamespace(code=f"code-{key}", prize=key) for key in winner_cards.PRIZE_KEYS]
    pdf = winner_cards.render_cards_pdf(event, cards, "https://app.example", lambda text: text, Brand())
    assert pdf.startswith(b"%PDF")
    assert b"/Count 4" in pdf


# --- scanning -----------------------------------------------------------------------------

def test_first_scan_binds_card_and_teammates_join(client, factory, rover, monkeypatch):
    monkeypatch.setitem(winner_cards.PRIZE_POINTS, "second", 3)  # bonus variant: points once per code
    code = make_cards(factory, rover["event"])["second"]

    login(client, rover["neil"])
    page = client.get(f"/redeem/{code}")
    assert page.status_code == 200 and "new_team_name" in page.text
    first = scan(client, code, new_team_name="Neil's Nerds")
    assert first.status_code == 200, first.text
    db = factory()
    team = db.query(Team).filter_by(name="Neil's Nerds", league_id=rover["league"]).one()
    card = db.query(QRCode).filter_by(code=code).one()
    assert card.bound_team_id == team.id
    assert db.query(TeamMembership).filter_by(user_id=rover["neil"], team_id=team.id).one().is_captain
    db.close()

    login(client, rover["zoe"])
    join_page = client.get(f"/redeem/{code}")
    assert join_page.status_code == 200
    assert "Neil&#39;s Nerds beitreten" in join_page.text or "Neil's Nerds beitreten" in join_page.text
    joined = scan(client, code)
    assert joined.status_code == 200, joined.text
    assert "Du bist jetzt im Team" in joined.text
    again = scan(client, code)
    assert again.status_code == 200 and "Du bist schon im Team" in again.text

    db = factory()
    assert db.query(TeamMembership).filter_by(user_id=rover["zoe"], team_id=team.id).count() == 1
    player = db.query(EventPlayer).filter_by(user_id=rover["zoe"], event_id=rover["event"]).one()
    assert (player.team_id, player.source) == (team.id, "qr")
    assert db.query(QRRedemption).filter_by(qr_code_id=card.id).count() == 1
    assert team_points(db, team.id) == 3
    assert db.query(QRCode).filter_by(code=code).one().use_count == 2
    db.close()


def test_player_of_another_team_tonight_is_refused(client, factory, rover):
    code = make_cards(factory, rover["event"])["second"]
    login(client, rover["neil"])
    assert scan(client, code, new_team_name="Neil's Nerds").status_code == 200
    login(client, rover["matin"])  # plays for Quizzly Bears tonight (score sheet)
    refused = scan(client, code)
    assert refused.status_code == 409
    assert "Quizzly Bears" in refused.text
    db = factory()
    team = db.query(Team).filter_by(name="Neil's Nerds").one()
    assert db.query(TeamMembership).filter_by(user_id=rover["matin"], team_id=team.id).count() == 0
    assert db.query(EventPlayer).filter_by(user_id=rover["matin"], event_id=rover["event"]).one().team_id != team.id
    db.close()


def test_team_of_another_league_cannot_take_the_card(client, factory, rover):
    code = make_cards(factory, rover["event"])["third"]
    login(client, rover["amy"])
    assert scan(client, code, team_id=str(rover["foreign"])).status_code == 400
    db = factory()
    assert db.query(QRCode).filter_by(code=code).one().bound_team_id is None
    assert db.query(QRRedemption).count() == 0
    db.close()


def test_used_up_card_refuses_further_players(client, factory, rover, monkeypatch):
    monkeypatch.setattr(winner_cards, "CARD_MAX_USES", 2)
    code = make_cards(factory, rover["event"])["third"]
    login(client, rover["neil"])
    assert scan(client, code, new_team_name="Third Wave").status_code == 200
    login(client, rover["zoe"])
    assert scan(client, code).status_code == 200
    login(client, rover["amy"])
    assert scan(client, code).status_code == 409
    db = factory()
    team = db.query(Team).filter_by(name="Third Wave").one()
    assert db.query(TeamMembership).filter_by(user_id=rover["amy"], team_id=team.id).count() == 0
    db.close()


def test_first_place_card_for_another_team_shows_notice_and_quizmaster_warning(client, factory, rover):
    code = make_cards(factory, rover["event"])["first"]
    login(client, rover["neil"])
    response = scan(client, code, new_team_name="Neil's Nerds")
    assert response.status_code == 200
    assert "Hinweis" in response.text and "Quizzly Bears" in response.text
    login(client, rover["ralf"])
    page = client.get("/quizmaster/")
    assert "Gewinnerkarte 1. Platz wurde von Neil" in page.text


def test_matching_first_place_card_has_no_notice(client, factory, rover):
    code = make_cards(factory, rover["event"])["first"]
    login(client, rover["matin"])
    response = scan(client, code, new_team_name="Quizzly Bears")
    assert response.status_code == 200
    assert "Hinweis" not in response.text
    login(client, rover["ralf"])
    page = client.get("/quizmaster/").text
    assert "Gewinnerkarten drucken" in page and "Gewinnerkarte 1. Platz" not in page


def test_estimate_card_grants_achievement_and_badge_without_points(client, factory, rover):
    code = make_cards(factory, rover["event"])["estimate"]
    login(client, rover["neil"])
    response = scan(client, code, new_team_name="Neil's Nerds")
    assert response.status_code == 200
    assert "Schätzfrage gewonnen" in response.text
    login(client, rover["zoe"])
    assert scan(client, code).status_code == 200
    db = factory()
    team = db.query(Team).filter_by(name="Neil's Nerds").one()
    assert db.query(TeamAchievement).filter_by(team_id=team.id).count() == 1
    assert team_points(db, team.id) == 0
    cards = winner_cards.estimate_card_nights(db, team.id)
    db.close()
    badges = {badge["key"]: badge for badge in team_badges([], team.id, cards)}
    assert badges["estimate"]["earned"] and badges["estimate"]["count"] == 1
