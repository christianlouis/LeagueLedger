#!/usr/bin/env python3
"""Mail after the quiz night (#229): opt-in, recipients, idempotency, unsubscribe."""
import base64
import json
import re
from datetime import date, datetime, time, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from itsdangerous import TimestampSigner
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.auth.middleware as auth_middleware
import app.db as app_db
from app import main, night_mail
from app.i18n import _po_catalog
from app.models import Base, Event, EventPlayer, League, NightMailDelivery, Team, TeamMembership, User
from app.quiz_results import STATUS_DRAFT, STATUS_PLANNED, ResultRow, replace_results
from app.security_config import get_secret_key, sign_value
from app.templates_config import templates
from app.views import night_mail as night_mail_view

ORIGIN = "http://testserver"
NIGHT_DAY = date(2026, 12, 10)
MORNING_AFTER = datetime.combine(NIGHT_DAY + timedelta(days=1), time(9, 30))
TEMPLATES = Path(__file__).resolve().parents[2] / "app" / "templates"


@pytest.fixture()
def factory(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    for module in (app_db, auth_middleware, night_mail_view):
        monkeypatch.setattr(module, "SessionLocal", session_factory)
    monkeypatch.setitem(templates.env.globals, "is_quizmaster", lambda user_id: False)

    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    for dep in (app_db.get_db, night_mail_view.get_db):
        main.app.dependency_overrides[dep] = override_get_db
    yield session_factory
    main.app.dependency_overrides.clear()
    engine.dispose()


@pytest.fixture()
def db(factory):
    session = factory()
    yield session
    session.close()


@pytest.fixture()
def client(factory):
    return TestClient(main.app, follow_redirects=False)


def login(client, user_id):
    payload = base64.b64encode(json.dumps({"user_id": user_id}).encode())
    client.cookies.set("session", TimestampSigner(main.SECRET_KEY).sign(payload).decode())


def user(db, name, opt_in=True, **extra):
    values = {"is_active": True, "is_verified": True, "night_mail_opt_in": opt_in}
    values.update(extra)
    account = User(username=name, email=f"{name}@example.com", **values)
    db.add(account)
    db.flush()
    return account


@pytest.fixture()
def world(db):
    """A night with seven teams; anna (EN) won, bert's team came last.

    carl played but did not opt in, dora is in the winning team but stayed at
    home, eve's address is unverified, fritz is deactivated.
    """
    league = League(name="Rover League", slug="rover", is_active=True)
    db.add(league)
    db.flush()
    anna = user(db, "anna", language="en")
    bert = user(db, "bert")
    carl = user(db, "carl", opt_in=False)
    dora = user(db, "dora")
    eve = user(db, "eve", is_verified=False)
    fritz = user(db, "fritz", is_active=False)
    event = Event(league_id=league.id, name="Pub Quiz", location="Irish Rover",
                  event_date=datetime.combine(NIGHT_DAY, time(20, 0)), source="manual")
    db.add(event)
    db.flush()
    replace_results(db, event, league, [
        ResultRow("Quizzly Bears", 70, players=["anna", "carl", "eve", "fritz"]),
        ResultRow("Team B", 60), ResultRow("Team C", 50), ResultRow("Team D", 40),
        ResultRow("Team E", 30), ResultRow("Team F", 20),
        ResultRow("Last Orders", 10, players=["bert"]),
    ])
    bears = db.query(Team).filter_by(name="Quizzly Bears").one()
    db.add(TeamMembership(user_id=dora.id, team_id=bears.id))
    upcoming = Event(league_id=league.id, name="Pub Quiz", location="Irish Rover", status=STATUS_PLANNED,
                     event_date=datetime.combine(NIGHT_DAY + timedelta(days=14), time(19, 30)))
    db.add(upcoming)
    db.commit()
    return {"league": league.id, "event": event.id, "anna": anna.id, "bert": bert.id, "carl": carl.id,
            "dora": dora.id, "eve": eve.id, "fritz": fritz.id}


@pytest.fixture()
def outbox():
    sent = []

    def send(email_to, subject, html, text, headers):
        sent.append({"to": email_to, "subject": subject, "html": html, "text": text, "headers": headers})
        return True

    send.sent = sent
    return send


# --- opt-in ------------------------------------------------------------------

def test_opt_in_is_off_for_new_and_existing_users(db):
    account = User(username="new", email="new@example.com")
    db.add(account)
    db.commit()
    assert account.night_mail_opt_in is False
    assert account.night_mail_opt_in_at is None


def test_profile_checkbox_switches_the_mail_on_and_off(client, factory, world):
    db = factory()
    db.get(User, world["carl"]).night_mail_opt_in = False
    db.commit()
    login(client, world["carl"])
    page = client.get("/auth/profile")
    assert page.status_code == 200
    assert 'id="night-mail"' in page.text and "Mail nach jedem Quizabend" in page.text
    assert 'name="night_mail" value="1" class="mt-1">' in page.text  # not ticked
    # One form, one button (#328): the profile form switches the mail on, and saving
    # it again without a change keeps the consent time.
    saved = client.post("/auth/save-profile", data={"night_mail": "1", "language": "de"}, headers={"Origin": ORIGIN})
    assert saved.status_code == 303
    db.expire_all()
    first = db.get(User, world["carl"]).night_mail_opt_in_at
    assert db.get(User, world["carl"]).night_mail_opt_in is True and first is not None
    client.post("/auth/save-profile", data={"night_mail": "1", "language": "de"}, headers={"Origin": ORIGIN})
    db.expire_all()
    assert db.get(User, world["carl"]).night_mail_opt_in_at == first
    client.post("/auth/save-profile", data={"language": "de"}, headers={"Origin": ORIGIN})
    db.expire_all()
    assert db.get(User, world["carl"]).night_mail_opt_in is False

    on = client.post("/auth/night-mail", data={"enabled": "1"}, headers={"Origin": ORIGIN})
    assert on.status_code == 303
    db.expire_all()
    carl = db.get(User, world["carl"])
    assert carl.night_mail_opt_in is True and carl.night_mail_opt_in_at is not None
    assert "checked" in client.get("/auth/profile").text.split('id="night-mail"')[1].split("</label>")[0]

    off = client.post("/auth/night-mail", data={}, headers={"Origin": ORIGIN})
    assert off.status_code == 303
    db.expire_all()
    carl = db.get(User, world["carl"])
    assert carl.night_mail_opt_in is False and carl.night_mail_opt_in_at is None
    db.close()


def test_opt_in_needs_login_and_same_origin(client, world):
    assert client.post("/auth/night-mail", data={"enabled": "1"},
                       headers={"Origin": ORIGIN}).headers["location"] == "/auth/login"
    login(client, world["carl"])
    assert client.post("/auth/night-mail", data={"enabled": "1"},
                       headers={"Origin": "https://evil.example"}).status_code == 403


def test_success_pages_offer_the_opt_in_only_when_off():
    block = templates.env.get_template("partials/night_mail_optin.html")
    off = User(id=3, username="x", email="x@example.com", night_mail_opt_in=False)
    on = User(id=3, username="x", email="x@example.com", night_mail_opt_in=True)
    assert 'action="/auth/night-mail"' in block.render(user=off, _=lambda s, **k: s)
    assert 'action="/auth/night-mail"' not in block.render(user=on, _=lambda s, **k: s)
    assert 'action="/auth/night-mail"' not in block.render(user=None, _=lambda s, **k: s)
    for name in ("checkin/success.html", "redeem_success.html", "redeem_card_success.html"):
        assert 'include "partials/night_mail_optin.html"' in (TEMPLATES / name).read_text()


# --- who gets a mail -----------------------------------------------------------

def test_only_opted_in_active_verified_players_of_the_night_get_a_mail(db, world, outbox):
    stats = night_mail.run(db, now=MORNING_AFTER, send=outbox)
    assert sorted(mail["to"] for mail in outbox.sent) == ["anna@example.com", "bert@example.com"]
    assert stats.sent == 2 and stats.failed == 0


def test_no_mail_before_nine_the_next_morning_and_none_for_old_nights(db, world, outbox):
    night_mail.run(db, now=MORNING_AFTER.replace(hour=8, minute=59), send=outbox)
    night_mail.run(db, now=datetime.combine(NIGHT_DAY, time(23, 0)), send=outbox)
    assert outbox.sent == []
    night_mail.run(db, now=MORNING_AFTER + timedelta(days=8), send=outbox)
    assert outbox.sent == []


def test_a_night_published_later_is_mailed_on_the_next_run(db, world, outbox):
    event = db.get(Event, world["event"])
    event.status = STATUS_DRAFT
    db.commit()
    night_mail.run(db, now=MORNING_AFTER, send=outbox)
    assert outbox.sent == []  # drafts are never mailed
    event = db.get(Event, world["event"])
    event.status = "published"
    db.commit()
    night_mail.run(db, now=MORNING_AFTER + timedelta(days=1, hours=5), send=outbox)
    assert len(outbox.sent) == 2


def test_draft_and_planned_nights_are_never_mailed(db, world, outbox):
    db.get(Event, world["event"]).status = STATUS_DRAFT
    db.commit()
    for days in range(0, 4):
        night_mail.run(db, now=MORNING_AFTER + timedelta(days=days), send=outbox)
    assert outbox.sent == []
    assert db.query(NightMailDelivery).count() == 0


# --- idempotency -----------------------------------------------------------------

def test_a_second_run_sends_nothing_again(db, world, outbox):
    night_mail.run(db, now=MORNING_AFTER, send=outbox)
    again = night_mail.run(db, now=MORNING_AFTER + timedelta(hours=1), send=outbox)
    assert len(outbox.sent) == 2
    assert again.sent == 0
    rows = db.query(NightMailDelivery).all()
    assert {(row.user_id, row.status) for row in rows} == {(world["anna"], "sent"), (world["bert"], "sent")}


def test_a_mail_claimed_by_a_crashed_run_is_not_repeated(db, world, outbox):
    db.add(NightMailDelivery(user_id=world["anna"], event_id=world["event"], status="sending"))
    db.commit()
    night_mail.run(db, now=MORNING_AFTER, send=outbox)
    assert [mail["to"] for mail in outbox.sent] == ["bert@example.com"]


def test_failed_sends_are_retried_a_few_times(db, world):
    calls = []

    def broken(email_to, *args):
        calls.append(email_to)
        return False

    for hour in range(5):
        night_mail.run(db, now=MORNING_AFTER + timedelta(hours=hour), send=broken)
    assert calls.count("anna@example.com") == night_mail.MAX_ATTEMPTS
    row = db.query(NightMailDelivery).filter_by(user_id=world["anna"]).one()
    assert row.status == "failed" and row.attempts == night_mail.MAX_ATTEMPTS


def test_claim_is_exclusive(db, world):
    assert night_mail.claim(db, world["anna"], world["event"]) is True
    assert night_mail.claim(db, world["anna"], world["event"]) is False


# --- content and language -----------------------------------------------------------

def test_mail_language_follows_the_recipient(db, world, outbox):
    night_mail.run(db, now=MORNING_AFTER, send=outbox)
    english = next(mail for mail in outbox.sent if mail["to"] == "anna@example.com")
    german = next(mail for mail in outbox.sent if mail["to"] == "bert@example.com")
    assert english["subject"] == "Quizzly Bears: place 1 – Irish Rover"
    assert german["subject"] == "Last Orders: Platz 7 – Irish Rover"
    assert "Your quiz night" in english["html"] and "Next quiz night" in english["text"]
    assert "Dein Quizabend" in german["html"] and "Nächster Quizabend" in german["text"]
    assert '<html lang="en">' in english["html"] and '<html lang="de">' in german["html"]


def test_mail_has_result_table_next_night_links_and_unsubscribe_headers(db, world, outbox):
    night_mail.run(db, now=MORNING_AFTER, send=outbox)
    mail = next(mail for mail in outbox.sent if mail["to"] == "bert@example.com")
    text = mail["text"]
    assert "Platz 7 von 7" in text
    assert "Last Orders hat 10 Quizpunkte geholt" in text
    # Top 5 plus the own team (7th), not the 6th.
    for name in ("Quizzly Bears", "Team B", "Team C", "Team D", "Team E", "Last Orders"):
        assert name in text
    assert "Team F" not in text
    assert "um 19:30 Uhr · Irish Rover" in text
    assert f"/leaderboard/nights/{world['event']}" in text and "/leagues/rover" in text
    token = night_mail.unsubscribe_token(world["bert"])
    assert mail["headers"]["List-Unsubscribe"] == f"<{night_mail.base_url()}/mail/unsubscribe?token={token}>"
    assert mail["headers"]["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    assert token in mail["html"] and token in text


def test_team_names_are_escaped_in_the_html_part(db, world, outbox):
    team = db.query(Team).filter_by(name="Last Orders").one()
    team.name = "<b>Orders</b>"
    db.commit()
    night_mail.run(db, now=MORNING_AFTER, send=outbox)
    mail = next(mail for mail in outbox.sent if mail["to"] == "bert@example.com")
    assert "<b>Orders</b>" not in mail["html"] and "&lt;b&gt;Orders&lt;/b&gt;" in mail["html"]


def test_new_mail_texts_are_translated():
    catalog = _po_catalog("de")
    english = _po_catalog("en")
    pattern = re.compile(r'''_\(\s*(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)')''')
    for name in ("email/night_mail.html", "email/night_mail.txt", "night_mail/unsubscribe.html",
                 "partials/night_mail_optin.html"):
        for match in pattern.finditer((TEMPLATES / name).read_text()):
            msgid = match.group(1) if match.group(1) is not None else match.group(2)
            assert catalog.get(msgid), msgid
            assert english.get(msgid), msgid
    source = (Path(night_mail.__file__)).read_text() + (Path(main.__file__).parent / "views" / "auth.py").read_text()
    for msgid in ("%(team)s: place %(place)s – %(night)s", "Your quiz night at %(night)s",
                  "Saved: you get a mail the morning after every quiz night you played.",
                  "Saved: you no longer get a mail after the quiz night."):
        assert msgid in source and catalog.get(msgid) and english.get(msgid)


# --- unsubscribe ------------------------------------------------------------------------

def test_unsubscribe_link_asks_first_then_switches_off(client, factory, world):
    token = night_mail.unsubscribe_token(world["anna"])
    page = client.get(f"/mail/unsubscribe?token={token}")
    assert page.status_code == 200
    assert 'action="/mail/unsubscribe"' in page.text
    assert "anna@example.com" not in page.text
    db = factory()
    assert db.get(User, world["anna"]).night_mail_opt_in is True  # GET changes nothing

    done = client.post("/mail/unsubscribe", data={"token": token}, headers={"Origin": ORIGIN})
    assert done.status_code == 200
    db.expire_all()
    assert db.get(User, world["anna"]).night_mail_opt_in is False
    assert client.get(f"/mail/unsubscribe?token={token}").status_code == 200
    db.close()


def test_rfc8058_one_click_post_without_cookies(client, factory, world):
    token = night_mail.unsubscribe_token(world["bert"])
    response = client.post(f"/mail/unsubscribe?token={token}", data={"List-Unsubscribe": "One-Click"})
    assert response.status_code == 200
    db = factory()
    assert db.get(User, world["bert"]).night_mail_opt_in is False
    assert db.get(User, world["anna"]).night_mail_opt_in is True
    db.close()


def test_unsubscribe_token_is_single_purpose_and_not_forgeable(client, factory, world):
    anna, bert = world["anna"], world["bert"]
    token = night_mail.unsubscribe_token(anna)
    assert night_mail.user_id_from_token(token) == anna
    signature = token.split(".", 1)[1]
    assert night_mail.user_id_from_token(f"{bert}.{signature}") is None
    assert night_mail.user_id_from_token(token + "x") is None
    assert night_mail.user_id_from_token("") is None
    assert night_mail.user_id_from_token("abc.def") is None
    # The same user id signed for another purpose (e.g. check-in) is no unsubscribe token.
    other = sign_value(get_secret_key(), "checkin", str(anna))
    assert night_mail.user_id_from_token(f"{anna}.{other}") is None
    for bad in (f"{bert}.{signature}", "nope"):
        assert client.get(f"/mail/unsubscribe?token={bad}").status_code == 400
        assert client.post(f"/mail/unsubscribe?token={bad}", data={}).status_code == 400
    db = factory()
    assert db.get(User, bert).night_mail_opt_in is True
    # The token logs nobody in.
    client.get(f"/mail/unsubscribe?token={token}")
    assert client.get("/auth/profile").status_code == 303
    db.close()


def test_unsubscribed_user_gets_no_further_mail(db, world, outbox):
    db.get(User, world["anna"]).night_mail_opt_in = False
    db.commit()
    night_mail.run(db, now=MORNING_AFTER, send=outbox)
    assert [mail["to"] for mail in outbox.sent] == ["bert@example.com"]


def test_export_contains_the_consent(db, world):
    from app.player_privacy import export_user_data

    night_mail.set_opt_in(db.get(User, world["carl"]), True)
    db.commit()
    data = export_user_data(db, db.get(User, world["carl"]))
    assert data["night_mail"]["opted_in"] is True and data["night_mail"]["opted_in_at"]


def test_dry_run_sends_and_records_nothing(db, world, outbox):
    stats = night_mail.run(db, now=MORNING_AFTER, send=outbox, dry_run=True)
    assert len(stats.planned) == 2
    assert outbox.sent == [] and db.query(NightMailDelivery).count() == 0


def test_player_list_entry_without_result_team_gets_no_mail(db, world, outbox):
    league = db.get(League, world["league"])
    loner = Team(name="No Result", league_id=league.id)
    db.add(loner)
    db.flush()
    dora = db.get(User, world["dora"])
    db.add(EventPlayer(event_id=world["event"], team_id=loner.id, user_id=dora.id, name="dora",
                       name_key="dora", source="checkin"))
    db.commit()
    night_mail.run(db, now=MORNING_AFTER, send=outbox)
    assert "dora@example.com" not in [mail["to"] for mail in outbox.sent]



# --- review follow-ups: CSRF, consent record, deletion, retention ---------------------

def test_signed_in_user_can_confirm_unsubscribe_with_origin_null(client, factory, world):
    """The confirm page sends Referrer-Policy: no-referrer, so the browser posts Origin: null."""
    login(client, world["anna"])
    token = night_mail.unsubscribe_token(world["anna"])
    page = client.get(f"/mail/unsubscribe?token={token}")
    assert page.headers["Referrer-Policy"] == "no-referrer"
    done = client.post("/mail/unsubscribe", data={"token": token}, headers={"Origin": "null"})
    assert done.status_code == 200
    db = factory()
    assert db.get(User, world["anna"]).night_mail_opt_in is False
    db.close()


def test_only_the_unsubscribe_endpoint_is_exempt_from_the_origin_check(client, world):
    login(client, world["carl"])
    assert client.post("/auth/night-mail", data={"enabled": "1"}, headers={"Origin": "null"}).status_code == 403


def test_opt_in_records_source_and_wording_version(client, factory, world):
    login(client, world["carl"])
    client.post("/auth/night-mail", data={"enabled": "1", "source": "offer"}, headers={"Origin": ORIGIN})
    db = factory()
    carl = db.get(User, world["carl"])
    assert carl.night_mail_opt_in_source == "offer"
    assert carl.night_mail_opt_in_version == night_mail.CONSENT_VERSION
    # Opting out clears the consent record, opting in from the profile records "profile".
    client.post("/auth/night-mail", data={"source": "profile"}, headers={"Origin": ORIGIN})
    db.expire_all()
    assert db.get(User, world["carl"]).night_mail_opt_in_source is None
    client.post("/auth/night-mail", data={"enabled": "1", "source": "nonsense"}, headers={"Origin": ORIGIN})
    db.expire_all()
    assert db.get(User, world["carl"]).night_mail_opt_in_source == "profile"
    db.close()


def test_opt_in_forms_name_their_source():
    assert 'name="source" value="offer"' in (TEMPLATES / "partials" / "night_mail_optin.html").read_text()
    assert 'action="/auth/save-profile"' in (TEMPLATES / "auth" / "profile.html").read_text()  # source "profile"


def test_export_contains_consent_source_and_version(db, world):
    from app.player_privacy import export_user_data

    night_mail.set_opt_in(db.get(User, world["carl"]), True, source="offer")
    db.commit()
    data = export_user_data(db, db.get(User, world["carl"]))["night_mail"]
    assert data["opted_in_source"] == "offer"
    assert data["consent_wording_version"] == night_mail.CONSENT_VERSION


def test_deleting_the_account_removes_the_delivery_log(client, factory, world, outbox):
    db = factory()
    night_mail.run(db, now=MORNING_AFTER, send=outbox)
    assert db.query(NightMailDelivery).filter_by(user_id=world["bert"]).count() == 1
    db.close()
    login(client, world["bert"])
    assert client.post("/auth/delete-account", headers={"Origin": ORIGIN}).status_code == 200
    db = factory()
    assert db.query(NightMailDelivery).filter_by(user_id=world["bert"]).count() == 0
    assert db.query(NightMailDelivery).filter_by(user_id=world["anna"]).count() == 1
    bert = db.get(User, world["bert"])
    assert bert.night_mail_opt_in is False and bert.night_mail_opt_in_source is None
    db.close()


def test_admin_user_delete_removes_the_delivery_log(client, factory, world, outbox):
    from app.views import admin as admin_view

    def override():
        session = factory()
        try:
            yield session
        finally:
            session.close()

    main.app.dependency_overrides[admin_view.get_db] = override
    db = factory()
    night_mail.run(db, now=MORNING_AFTER, send=outbox)
    boss = User(username="boss", email="boss@example.com", is_active=True, is_admin=True)
    db.add(boss)
    db.commit()
    boss_id = boss.id
    db.close()
    login(client, boss_id)
    page = client.get("/admin/user", headers={"Origin": ORIGIN})
    token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
    assert client.post(f"/admin/user/{world['bert']}/delete", data={"csrf_token": token},
                       headers={"Origin": ORIGIN}, follow_redirects=False).status_code == 303
    db = factory()
    assert db.get(User, world["bert"]) is None
    assert db.query(NightMailDelivery).filter_by(user_id=world["bert"]).count() == 0
    assert db.query(NightMailDelivery).filter_by(user_id=world["anna"]).count() == 1
    db.close()


def test_each_run_prunes_deliveries_older_than_90_days(db, world, outbox):
    old = night_mail._utcnow() - timedelta(days=night_mail.RETENTION_DAYS + 1)
    recent = night_mail._utcnow() - timedelta(days=night_mail.RETENTION_DAYS - 1)
    db.add_all([
        NightMailDelivery(user_id=world["carl"], event_id=world["event"], status="sent", created_at=old),
        NightMailDelivery(user_id=world["dora"], event_id=world["event"], status="sent", created_at=recent),
    ])
    db.commit()
    stats = night_mail.run(db, now=MORNING_AFTER, send=outbox)
    assert stats.pruned == 1
    remaining = {row.user_id for row in db.query(NightMailDelivery)}
    assert world["carl"] not in remaining and world["dora"] in remaining
    assert {world["anna"], world["bert"]} <= remaining


def test_opt_out_between_reading_recipients_and_sending_is_respected(db, factory, world, outbox, monkeypatch):
    original = night_mail.recipients

    def recipients_then_unsubscribe(session, event):
        found = original(session, event)
        other = factory()
        other.get(User, world["anna"]).night_mail_opt_in = False
        other.commit()
        other.close()
        return found

    monkeypatch.setattr(night_mail, "recipients", recipients_then_unsubscribe)
    stats = night_mail.run(db, now=MORNING_AFTER, send=outbox)
    assert [mail["to"] for mail in outbox.sent] == ["bert@example.com"]
    assert stats.skipped == 1
