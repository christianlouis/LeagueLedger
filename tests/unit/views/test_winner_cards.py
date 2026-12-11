#!/usr/bin/env python3
"""Winner cards (#261): one QR code per prize, first scan binds, later scans join."""
import base64
import json
import re
from datetime import date, datetime, time, timedelta

import pytest
from fastapi.testclient import TestClient
from itsdangerous import TimestampSigner
from sqlalchemy import create_engine
from sqlalchemy import event as sa_event
from sqlalchemy.exc import IntegrityError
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
    TeamJoinRequest,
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

    @sa_event.listens_for(engine, "connect")
    def enforce_foreign_keys(connection, _record):
        # Like MySQL: a dangling foreign key (e.g. a card bound to a deleted team) fails.
        connection.execute("PRAGMA foreign_keys=ON")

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


ADMIN_CSRF = "admin-csrf-test-token"


def login(client, user_id):
    payload = base64.b64encode(json.dumps({"user_id": user_id, "admin_csrf_token": ADMIN_CSRF}).encode())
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
    assert "Gewinnerkarten drucken" in page and "Gewinnerkarte 1. Platz wurde" not in page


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


# --- review fixes: merge/delete, races, join window, join requests, reset, cancel, move ---

def bind(client, factory, rover, prize="second", user="neil", **choice):
    code = make_cards(factory, rover["event"])[prize]
    login(client, rover[user])
    assert scan(client, code, **(choice or {"new_team_name": "Neil's Nerds"})).status_code == 200
    return code


def test_merge_moves_bound_card_to_target_team(client, factory, rover):
    from app.team_merge import merge_teams

    code = bind(client, factory, rover, new_team_name="Neils Nerdz")
    db = factory()
    source = db.query(Team).filter_by(name="Neils Nerdz").one()
    target = db.query(Team).filter_by(name="Neil's Nerds").one()
    merge_teams(db, source, target)
    db.commit()  # PRAGMA foreign_keys=ON: a card left on the deleted team would fail here
    assert db.query(QRCode).filter_by(code=code).one().bound_team_id == target.id
    db.close()


def test_admin_team_delete_unbinds_the_card(client, factory, rover, monkeypatch):
    from app.views import admin as admin_view

    monkeypatch.setattr(admin_view, "SessionLocal", factory)

    def override():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    main.app.dependency_overrides[admin_view.get_db] = override
    code = bind(client, factory, rover, new_team_name="Short Lived")
    db = factory()
    db.add(User(username="boss", email="boss@example.com", is_active=True, is_admin=True))
    db.commit()
    boss = db.query(User).filter_by(username="boss").one().id
    team = db.query(Team).filter_by(name="Short Lived").one().id
    db.close()
    login(client, boss)
    assert client.post(f"/admin/team/{team}/delete", data={"csrf_token": ADMIN_CSRF}, headers={"Origin": "http://testserver"}).status_code == 303
    db = factory()
    assert db.get(Team, team) is None
    assert db.query(QRCode).filter_by(code=code).one().bound_team_id is None
    db.close()


def test_bound_team_foreign_key_nulls_itself_on_delete(factory):
    fk = next(fk for fk in QRCode.__table__.foreign_keys if fk.parent.name == "bound_team_id")
    assert fk.ondelete == "SET NULL"


def test_race_on_join_redirects_back_to_the_card(client, factory, rover, monkeypatch):
    code = bind(client, factory, rover)

    def collide(*args, **kwargs):
        raise IntegrityError("INSERT", {}, Exception("duplicate"))

    monkeypatch.setattr(redeem_view, "join_bound_team", collide)
    login(client, rover["zoe"])
    response = scan(client, code)
    assert response.status_code == 303 and response.headers["location"] == f"/redeem/{code}"


def test_race_on_new_team_name_redirects_back_to_the_card(client, factory, rover, monkeypatch):
    code = make_cards(factory, rover["event"])["third"]

    def collide(*args, **kwargs):
        raise IntegrityError("INSERT", {}, Exception("duplicate team name"))

    monkeypatch.setattr(redeem_view, "resolve_team_choice", collide)
    login(client, rover["neil"])
    response = scan(client, code, new_team_name="Twin Phones")
    assert response.status_code == 303 and response.headers["location"] == f"/redeem/{code}"
    db = factory()
    assert db.query(QRCode).filter_by(code=code).one().bound_team_id is None
    db.close()


def after_the_night(monkeypatch, rover, factory, hours=7, days=1):
    db = factory()
    night = db.get(Event, rover["event"]).event_date.date()
    db.close()
    monkeypatch.setattr(winner_cards, "local_now", lambda: datetime.combine(night + timedelta(days=days), time(hours)))


def test_later_scans_join_for_one_week(client, factory, rover, monkeypatch):
    code = bind(client, factory, rover)
    after_the_night(monkeypatch, rover, factory, hours=23, days=winner_cards.CARD_VALID_DAYS)
    login(client, rover["zoe"])
    assert scan(client, code).status_code == 200  # last day of the week: still joins

    after_the_night(monkeypatch, rover, factory, hours=0, days=winner_cards.CARD_VALID_DAYS + 1)
    login(client, rover["amy"])
    page = client.get(f"/redeem/{code}")
    assert page.status_code == 200
    assert "Zur Teamseite" in page.text and "beitreten</button>" not in page.text
    late = scan(client, code)
    assert late.status_code == 303 and late.headers["location"] == f"/redeem/{code}"
    db = factory()
    team = db.query(Team).filter_by(name="Neil's Nerds").one()
    assert db.query(TeamMembership).filter_by(user_id=rover["amy"], team_id=team.id).count() == 0
    assert db.query(TeamMembership).filter_by(user_id=rover["zoe"], team_id=team.id).count() == 1
    db.close()


def test_first_scan_still_binds_after_the_night(client, factory, rover, monkeypatch):
    after_the_night(monkeypatch, rover, factory, hours=20)
    code = make_cards(factory, rover["event"])["third"]
    login(client, rover["neil"])
    assert scan(client, code, new_team_name="Late Registrants").status_code == 200
    db = factory()
    assert db.query(QRCode).filter_by(code=code).one().bound_team.name == "Late Registrants"
    db.close()


def test_card_for_team_with_members_sends_join_requests(client, factory, rover, monkeypatch):
    mails = []

    async def fake_mail(**kwargs):
        mails.append(kwargs)
        return True

    monkeypatch.setattr("app.utils.mail.send_team_join_request_notification", fake_mail)
    db = factory()
    nerds = db.query(Team).filter_by(name="Neil's Nerds").one()
    db.add(TeamMembership(user_id=rover["amy"], team_id=nerds.id, is_captain=True))
    db.commit()
    nerds_id = nerds.id
    db.close()

    code = bind(client, factory, rover, user="amy", team_id=str(nerds_id))
    db = factory()
    assert db.query(QRCode).filter_by(code=code).one().join_by_request is True
    db.close()

    login(client, rover["zoe"])
    assert "Beitritt bei" in client.get(f"/redeem/{code}").text
    response = scan(client, code)
    assert response.status_code == 200, response.text
    assert "Beitrittsanfrage ist beim Teamkapitän" in response.text
    assert scan(client, code).status_code == 200  # repeat: no second request
    db = factory()
    assert db.query(TeamMembership).filter_by(user_id=rover["zoe"], team_id=nerds_id).count() == 0
    assert db.query(TeamJoinRequest).filter_by(user_id=rover["zoe"], team_id=nerds_id, status="pending").count() == 1
    player = db.query(EventPlayer).filter_by(user_id=rover["zoe"], event_id=rover["event"]).one()
    assert player.team_id == nerds_id
    db.close()
    assert [mail["captain_email"] for mail in mails] == ["amy@example.com"]


def test_new_team_card_joins_directly(client, factory, rover):
    code = bind(client, factory, rover)
    db = factory()
    assert not db.query(QRCode).filter_by(code=code).one().join_by_request
    db.close()


def test_cards_of_a_cancelled_night_stop_working(client, factory, rover):
    code = make_cards(factory, rover["event"])["first"]
    db = factory()
    db.get(Event, rover["event"]).status = "cancelled"
    db.commit()
    db.close()
    login(client, rover["neil"])
    assert client.get(f"/redeem/{code}").status_code == 410
    refused = scan(client, code, new_team_name="Neil's Nerds")
    assert refused.status_code == 410 and "abgesagt" in refused.text
    db = factory()
    assert db.query(QRCode).filter_by(code=code).one().bound_team_id is None
    db.close()


def test_moving_a_planned_night_moves_the_card_expiry(factory, rover):
    from app.schedule import move_night

    db = factory()
    day = date.today() + timedelta(days=7)
    night = Event(league_id=rover["league"], name="Quiz", location="Irish Rover",
                  event_date=datetime.combine(day, time(20)), source="manual", status="planned")
    db.add(night)
    db.commit()
    winner_cards.ensure_winner_cards(db, night)
    new_day = day + timedelta(days=3)
    move_night(db, night, new_day, time(19, 30))
    db.commit()
    expiries = {card.expires_at for card in db.query(QRCode).filter_by(event_id=night.id)}
    assert expiries == {winner_cards.card_expiry(night)}
    assert min(expiries).date() == new_day + timedelta(days=winner_cards.CARD_VALID_DAYS)
    db.close()


def test_quizmaster_resets_a_card(client, factory, rover):
    code = bind(client, factory, rover, prize="estimate")
    login(client, rover["zoe"])
    assert scan(client, code).status_code == 200
    db = factory()
    card = db.query(QRCode).filter_by(code=code).one()
    card_id, team_id = card.id, card.bound_team_id
    db.close()
    url = f"/quizmaster/events/{rover['event']}/winner-cards/{card_id}/reset"

    login(client, rover["olga"])  # quizmaster of another league
    assert client.post(url, data={"csrf_token": "x"}, headers={"Origin": ORIGIN}).status_code == 403

    login(client, rover["ralf"])
    page = client.get("/quizmaster/")
    assert url in page.text and "Karte zurücksetzen" in page.text
    token = csrf_from(page.text)
    assert client.post(url, data={"csrf_token": "forged"}, headers={"Origin": ORIGIN}).status_code == 403
    response = client.post(url, data={"csrf_token": token}, headers={"Origin": ORIGIN})
    assert response.status_code == 303
    db = factory()
    card = db.get(QRCode, card_id)
    assert (card.bound_team_id, card.use_count) == (None, 0)
    assert db.query(TeamAchievement).filter_by(qr_code_id=card_id).count() == 0
    assert db.query(QRRedemption).filter_by(qr_code_id=card_id).count() == 0
    assert db.query(TeamMembership).filter_by(user_id=rover["zoe"], team_id=team_id).count() == 1
    db.close()
    assert "Gewinnerkarte zurückgesetzt" in client.get(response.headers["location"]).text

    login(client, rover["amy"])  # the card registers a team again
    assert scan(client, code, new_team_name="Amy's Aces").status_code == 200
