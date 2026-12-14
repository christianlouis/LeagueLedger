#!/usr/bin/env python3
"""Team sign-ups for quiz nights and news on the wallet passes."""
import re
from datetime import datetime, time, timedelta

import pytest

from app import localtime, night_signups, wallet, wallet_apple, wallet_google
from app.models import (
    Event,
    League,
    LeagueQuizmaster,
    Team,
    TeamMembership,
    TeamNightSignup,
    User,
    WalletNews,
    WalletPass,
)
from app.quiz_results import STATUS_CANCELLED, STATUS_PLANNED
from app.team_merge import merge_teams


def _night(db, league, when, status=STATUS_PLANNED, location="Irish Rover"):
    event = Event(name="Pub Quiz", league_id=league.id, location=location, source="manual",
                  event_date=when, status=status)
    db.add(event)
    db.commit()
    return event


@pytest.fixture()
def setup(db_session):
    rover = League(name="Irish Rover", slug="irish-rover", is_active=True)
    other = League(name="Other", slug="other", is_active=True)
    db_session.add_all([rover, other])
    db_session.commit()
    bears = Team(name="Quizzly Bears", league_id=rover.id)
    fiction = Team(name="Pub Fiction", league_id=rover.id)
    anna = User(username="anna", email="anna@example.org", is_active=True, language="de")  # captain
    bob = User(username="bob", email="bob@example.org", is_active=True)  # member
    carl = User(username="carl", email="carl@example.org", is_active=True)  # outsider
    qm = User(username="padraic", email="qm@example.org", is_active=True)
    db_session.add_all([bears, fiction, anna, bob, carl, qm])
    db_session.commit()
    db_session.add_all([
        TeamMembership(user_id=anna.id, team_id=bears.id, is_captain=True),
        TeamMembership(user_id=bob.id, team_id=bears.id),
        LeagueQuizmaster(league_id=rover.id, user_id=qm.id, venue="Irish Rover"),
    ])
    db_session.commit()
    tomorrow = datetime.combine(localtime.local_today() + timedelta(days=1), time(19, 0))
    nxt = _night(db_session, rover, tomorrow)
    later = _night(db_session, rover, tomorrow + timedelta(days=7))
    return {"rover": rover, "other": other, "bears": bears, "fiction": fiction, "anna": anna, "bob": bob,
            "carl": carl, "qm": qm, "next": nxt, "later": later}


@pytest.fixture()
def pushes(monkeypatch):
    calls = []
    monkeypatch.setattr(night_signups, "push_news_later", lambda news_id: calls.append(news_id))
    return calls


def login(client, user):
    client.get(f"/_test/login/{user.id}")


def team_token(client, team_id):
    page = client.get(f"/teams/{team_id}")
    assert page.status_code == 200, page.text
    return re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)


# --- domain -------------------------------------------------------------------------------


def test_sign_up_is_idempotent_and_only_for_open_nights(db_session, setup):
    bears, nxt = setup["bears"], setup["next"]
    assert night_signups.sign_up(db_session, bears, nxt, setup["anna"]) is True
    assert night_signups.sign_up(db_session, bears, nxt, setup["bob"]) is False
    db_session.commit()
    assert db_session.query(TeamNightSignup).count() == 1
    past = _night(db_session, setup["rover"], datetime.combine(localtime.local_today() - timedelta(days=2), time(19)))
    cancelled = _night(db_session, setup["rover"], nxt.event_date + timedelta(days=3), status=STATUS_CANCELLED)
    foreign = _night(db_session, setup["other"], nxt.event_date)
    assert not night_signups.can_sign_up(past, bears)
    assert not night_signups.can_sign_up(cancelled, bears)
    assert not night_signups.can_sign_up(foreign, bears)
    assert night_signups.signups_by_event(db_session, [nxt.id]) == {nxt.id: ["Quizzly Bears"]}
    assert night_signups.withdraw(db_session, bears, nxt) is True
    assert night_signups.withdraw(db_session, bears, nxt) is False


def test_reminders_day_and_eve(db_session, setup):
    bears, fiction, nxt = setup["bears"], setup["fiction"], setup["next"]
    day = nxt.event_date.date()
    eve = datetime.combine(day - timedelta(days=1), time(18, 30))
    # Evening before: only teams that signed up.
    assert night_signups.current_news(db_session, bears, "en", now_local=eve) is None
    night_signups.sign_up(db_session, bears, nxt, setup["anna"])
    db_session.commit()
    news = night_signups.current_news(db_session, bears, "en", now_local=eve)
    assert news["key"] == f"e{nxt.id}" and news["text"].startswith("Tomorrow: quiz night at Irish Rover")
    assert night_signups.current_news(db_session, bears, "en",
                                      now_local=datetime.combine(day - timedelta(days=1), time(17))) is None
    # Quiz day from 10:00: every team of the league.
    morning = datetime.combine(day, time(10, 5))
    assert night_signups.current_news(db_session, bears, "de", now_local=morning)["text"] == (
        "Heute um 19:00: Quizabend im Irish Rover. Dein Team will kommen, bis später!")
    other = night_signups.current_news(db_session, fiction, "en", now_local=morning)
    assert other["key"] == f"d{nxt.id}" and "Coming? Let the pub know" in other["text"]
    # Over three hours after the start: gone.
    assert night_signups.current_news(db_session, fiction, "en",
                                      now_local=datetime.combine(day, time(22, 30))) is None


def test_news_filtering_and_limits(db_session, setup):
    bears, fiction, nxt = setup["bears"], setup["fiction"], setup["next"]
    noon = datetime.combine(nxt.event_date.date() - timedelta(days=3), time(12))
    for i in range(night_signups.TEAM_NEWS_PER_DAY):
        assert night_signups.post_team_news(db_session, bears, setup["anna"], f"  Hello   {i} ")
    db_session.commit()
    assert night_signups.post_team_news(db_session, bears, setup["anna"], "one too many") is None
    news = night_signups.current_news(db_session, bears, "en", now_local=noon)
    assert news["text"] == f"Hello {night_signups.TEAM_NEWS_PER_DAY - 1}"
    assert night_signups.current_news(db_session, fiction, "en", now_local=noon) is None

    # Night news for signed-up teams only, or for the whole league.
    night_signups.sign_up(db_session, fiction, nxt, None)
    only = night_signups.post_night_news(db_session, nxt, setup["qm"], "Starts later", signed_only=True)
    db_session.commit()
    assert night_signups.current_news(db_session, fiction, "en", now_local=noon)["key"] == f"n{only.id}"
    assert night_signups.current_news(db_session, bears, "en", now_local=noon)["text"].startswith("Hello")
    everyone = night_signups.post_night_news(db_session, nxt, setup["qm"], "Free crisps", signed_only=False)
    db_session.commit()
    assert night_signups.current_news(db_session, bears, "en", now_local=noon)["key"] == f"n{everyone.id}"
    assert sorted(night_signups.news_team_ids(db_session, everyone)) == sorted([bears.id, fiction.id])
    assert night_signups.news_team_ids(db_session, only) == [fiction.id]

    # Old news is gone after NEWS_HOURS.
    db_session.query(WalletNews).update({"created_at": wallet.utcnow() - timedelta(hours=25)})
    db_session.commit()
    assert night_signups.current_news(db_session, bears, "en", now_local=noon) is None


def test_cancellation_note_only_when_teams_signed_up(db_session, setup):
    nxt = setup["next"]
    assert night_signups.note_cancellation(db_session, nxt, setup["qm"]) is None
    night_signups.sign_up(db_session, setup["bears"], nxt, None)
    news = night_signups.note_cancellation(db_session, nxt, setup["qm"])
    db_session.commit()
    text = night_signups.current_news(db_session, setup["bears"], "de",
                                      now_local=nxt.event_date - timedelta(days=3))["text"]
    assert text.startswith("Abgesagt: Der Quizabend am") and news.kind == "cancelled"
    assert night_signups.current_news(db_session, setup["fiction"], "en",
                                      now_local=nxt.event_date - timedelta(days=3)) is None


def test_merge_moves_signups(db_session, setup):
    bears, fiction, nxt, later = setup["bears"], setup["fiction"], setup["next"], setup["later"]
    night_signups.sign_up(db_session, bears, nxt, None)
    night_signups.sign_up(db_session, fiction, nxt, None)
    night_signups.sign_up(db_session, fiction, later, None)
    db_session.commit()
    merge_teams(db_session, fiction, bears)
    db_session.commit()
    assert sorted(night_signups.signed_event_ids(db_session, bears.id)) == sorted([nxt.id, later.id])
    assert db_session.query(TeamNightSignup).count() == 2


# --- wallet ---------------------------------------------------------------------------------


def test_refresh_adds_a_google_message_for_new_news(db_session, setup, monkeypatch):
    monkeypatch.setattr(wallet, "apple_enabled", lambda: False)
    bears = setup["bears"]
    wallet_pass = WalletPass(serial=wallet.new_serial(), user_id=setup["anna"].id, team_id=bears.id, google=True)
    db_session.add(wallet_pass)
    db_session.commit()
    messages = []

    def run():
        return wallet.refresh_passes(db_session, push=lambda tokens: [], patch_google=lambda p, c: True,
                                     add_google_message=lambda p, news: messages.append(news["key"]),
                                     team_ids=[bears.id])

    run()  # baseline
    assert messages == []
    news = night_signups.post_team_news(db_session, bears, setup["anna"], "Meet at the bar")
    db_session.commit()
    run()
    assert messages == [f"n{news.id}"]
    db_session.refresh(wallet_pass)
    assert wallet_pass.news_key == f"n{news.id}"
    run()  # unchanged: nothing new
    assert messages == [f"n{news.id}"]
    assert wallet.refresh_passes(db_session, team_ids=[])["checked"] == 0


def test_pass_shows_news_on_apple_back_and_google_module(db_session, setup):
    from types import SimpleNamespace

    bears = setup["bears"]
    wallet_pass = WalletPass(serial=wallet.new_serial(), user_id=setup["anna"].id, team_id=bears.id)
    db_session.add(wallet_pass)
    night_signups.post_team_news(db_session, bears, setup["anna"], "Meet at the bar")
    db_session.commit()
    content = wallet.pass_content(db_session, wallet_pass)
    assert content["news"]["text"] == "Meet at the bar"
    data = wallet_apple.pass_json(SimpleNamespace(pass_type_id="pass.test", team_id="TEAM"), wallet_pass, content)
    field = data["generic"]["backFields"][0]
    assert field["key"] == "news" and field["changeMessage"] == "%@" and field["value"] == "Meet at the bar"
    cfg = wallet_google.GoogleWalletConfig(issuer_id="3388000000012345678", client_email="x", private_key="k",
                                           private_key_id=None, token_uri="https://oauth2.example/token")
    obj = wallet_google.generic_object(cfg, wallet_pass, content)
    assert obj["textModulesData"][0]["body"] == "Meet at the bar"


def test_google_add_message_posts_a_notifying_message(monkeypatch):
    calls = []

    class FakeResponse:
        status_code, text = 200, ""

    class FakeClient:
        def post(self, url, json=None, headers=None, **kwargs):
            calls.append((url, json, headers))
            return FakeResponse()

    monkeypatch.setattr(wallet_google, "access_token", lambda cfg, client: "abc")
    cfg = wallet_google.GoogleWalletConfig(issuer_id="3388000000012345678", client_email="x", private_key="k",
                                           private_key_id=None, token_uri="https://oauth2.example/token")
    wallet_pass = WalletPass(serial="s1", user_id=1, team_id=1)
    assert wallet_google.add_message(wallet_pass, {"key": "n5", "text": "Hi", "title": "Irish Rover"},
                                     cfg=cfg, client=FakeClient()) is True
    url, body, headers = calls[-1]
    assert url.endswith("/genericObject/3388000000012345678.s1/addMessage") and headers["Authorization"] == "Bearer abc"
    assert body["message"] == {"id": "news-n5", "header": "Irish Rover", "body": "Hi",
                               "messageType": "TEXT_AND_NOTIFY"}
    FakeResponse.status_code = 429
    assert wallet_google.add_message(wallet_pass, {"key": "n6", "text": "Hi"}, cfg=cfg, client=FakeClient()) is False


# --- routes ---------------------------------------------------------------------------------


def test_member_signs_up_on_the_team_page(client, db_session, setup):
    bears, nxt = setup["bears"], setup["next"]
    login(client, setup["bob"])
    page = client.get(f"/teams/{bears.id}")
    assert "Wir kommen vermutlich" in page.text or "We will probably come" in page.text
    assert "Nachricht an Dein Team" not in page.text and "Message to your team" not in page.text  # not a captain
    tok = team_token(client, bears.id)
    response = client.post(f"/teams/{bears.id}/nights/{nxt.id}/signup", data={"csrf_token": tok},
                           follow_redirects=False)
    assert response.headers["location"] == f"/teams/{bears.id}?nights=signed#nights"
    db_session.expire_all()
    assert night_signups.signed_event_ids(db_session, bears.id) == {nxt.id}
    client.post(f"/teams/{bears.id}/nights/{nxt.id}/withdraw", data={"csrf_token": tok})
    db_session.expire_all()
    assert night_signups.signed_event_ids(db_session, bears.id) == set()


def test_outsider_and_bad_token_are_refused(client, db_session, setup):
    bears, nxt = setup["bears"], setup["next"]
    login(client, setup["bob"])
    tok = team_token(client, bears.id)  # same session token, then another user
    login(client, setup["carl"])
    response = client.post(f"/teams/{bears.id}/nights/{nxt.id}/signup", data={"csrf_token": tok},
                           follow_redirects=False)
    assert response.headers["location"].endswith("nights=error#nights")
    login(client, setup["bob"])
    client.post(f"/teams/{bears.id}/nights/{nxt.id}/signup", data={"csrf_token": "nope"})
    assert db_session.query(TeamNightSignup).count() == 0


def test_captain_sends_team_news(client, db_session, setup, pushes):
    bears = setup["bears"]
    login(client, setup["bob"])
    tok = team_token(client, bears.id)
    refused = client.post(f"/teams/{bears.id}/news", data={"csrf_token": tok, "text": "Hi"},
                          follow_redirects=False)
    assert refused.headers["location"].endswith("nights=error#nights") and pushes == []
    login(client, setup["anna"])
    tok = team_token(client, bears.id)
    sent = client.post(f"/teams/{bears.id}/news", data={"csrf_token": tok, "text": "Meet at 18:45"},
                       follow_redirects=False)
    assert sent.headers["location"].endswith("nights=sent#nights")
    news = db_session.query(WalletNews).one()
    assert news.text == "Meet at 18:45" and pushes == [news.id]
    empty = client.post(f"/teams/{bears.id}/news", data={"csrf_token": tok, "text": "   "},
                        follow_redirects=False)
    assert empty.headers["location"].endswith("nights=empty#nights")


def test_quizmaster_sees_signups_sends_news_and_cancels(client, db_session, setup, pushes):
    nxt = setup["next"]
    night_signups.sign_up(db_session, setup["bears"], nxt, None)
    db_session.commit()
    login(client, setup["qm"])
    page = client.get("/quizmaster/schedule")
    assert "Quizzly Bears" in page.text
    tok = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
    sent = client.post(f"/quizmaster/schedule/{nxt.id}/news",
                       data={"csrf_token": tok, "text": "Starts 30 min later", "audience": "signed"},
                       follow_redirects=False)
    assert sent.status_code == 303 and "done=news_sent" in sent.headers["location"]
    news = db_session.query(WalletNews).one()
    assert news.signed_only is True and news.kind == "night" and pushes == [news.id]
    cancelled = client.post(f"/quizmaster/schedule/{nxt.id}/cancel", data={"csrf_token": tok},
                            follow_redirects=False)
    assert cancelled.status_code == 303
    db_session.expire_all()
    note = db_session.query(WalletNews).filter_by(kind="cancelled").one()
    assert pushes == [news.id, note.id]


def test_outsider_cannot_message_a_night(client, db_session, setup, pushes):
    login(client, setup["carl"])
    response = client.post(f"/quizmaster/schedule/{setup['next'].id}/news",
                           data={"csrf_token": "x", "text": "Spam"}, follow_redirects=False)
    assert response.status_code == 303 and db_session.query(WalletNews).count() == 0 and pushes == []
