#!/usr/bin/env python3
"""Questions and answers of a night for checked-in players (#228)."""
from datetime import datetime, timedelta

import httpx
import pytest

from app import night_answers
from app.models import Event, EventPlayer, League, Team, User
from app.quiz_results import ResultRow, compute_signature, replace_results, verify_signature

SECRET = "night-answers-test-secret-0123456789"
BASE = "http://quizarium.test/api/leagueledger/v1/night-answers"
EXTERNAL_ID = "quizarium-kit-0123456789abcdef0123456789abcdef"

ANSWERS = {
    "version": 1,
    "event_id": EXTERNAL_ID,
    "title": {"de": "Rover-Quiz 117", "en": "Rover quiz 117"},
    "rounds": [
        {"title": {"de": "Allgemeinwissen", "en": "General knowledge"}, "kind": "general", "questions": [
            {"n": 1, "question": {"de": "Hauptstadt von Irland?", "en": "Capital of Ireland?"},
             "answer": "Dublin", "accepted": ["Baile Átha Cliath", "Dublin"]},
            {"n": 2, "question": "Wie viele Beine hat eine Spinne?", "answer": "8", "bonus": 2},
        ]},
        {"title": "Musik", "kind": "music", "questions": [
            {"n": 1, "question": {"de": "Titel 1", "en": "Track 1"}, "answer": "U2 — One"},
        ]},
        {"title": "Leer", "questions": []},
        "garbage",
    ],
}


@pytest.fixture(autouse=True)
def clean_cache():
    night_answers.clear_cache()
    yield
    night_answers.clear_cache()


@pytest.fixture()
def feature_on(monkeypatch):
    monkeypatch.setenv("NIGHT_ANSWERS_ENABLED", "1")
    monkeypatch.setenv("NIGHT_ANSWERS_URL", BASE)
    monkeypatch.setenv("NIGHT_ANSWERS_SECRET", SECRET)


@pytest.fixture()
def quizarium(monkeypatch):
    """Fake Quizarium endpoint; checks LeagueLedger's signature like the real one must."""
    calls = []
    state = {"status": 200, "body": ANSWERS}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        external_id = request.url.path.rsplit("/", 1)[-1]
        error = verify_signature([SECRET], request.headers.get("X-LeagueLedger-Timestamp"),
                                 request.headers.get("X-LeagueLedger-Signature"),
                                 ("night-answers:" + external_id).encode())
        if error:
            return httpx.Response(401, json={"error": error})
        return httpx.Response(state["status"], json=state["body"])

    real_client = httpx.Client
    monkeypatch.setattr(night_answers.httpx, "Client",
                        lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs))
    return {"calls": calls, "state": state}


@pytest.fixture()
def setup(db_session):
    league = League(name="Irish Rover", slug="irish-rover", is_active=True)
    player = User(username="mara", email="mara@example.com")
    other = User(username="otto", email="otto@example.com")
    db_session.add_all([league, player, other])
    db_session.commit()
    return league, player, other


def make_night(db_session, league, when, source="quizarium", external_id=EXTERNAL_ID, status="published",
               checked_in=None):
    event = Event(name="Pub Quiz", league_id=league.id, location="Irish Rover", source=source,
                  external_id=external_id, event_date=when, status=status)
    db_session.add(event)
    db_session.flush()
    replace_results(db_session, event, league, [ResultRow("Quizzly Bears", None, round_scores=[9, 9]),
                                                ResultRow("Pub Fiction", None, round_scores=[5, 8])])
    if checked_in is not None:
        team = db_session.query(Team).filter_by(name="Quizzly Bears").one()
        db_session.add(EventPlayer(event_id=event.id, team_id=team.id, user_id=checked_in.id,
                                   name=checked_in.username, name_key=checked_in.username, source="checkin"))
    db_session.commit()
    return event


def recent():
    return datetime.now() - timedelta(days=2)


def login(client, user):
    client.get(f"/_test/login/{user.id}")


# --------------------------------------------------------------------------- #
# Access rules
# --------------------------------------------------------------------------- #

def test_feature_is_off_by_default(monkeypatch, db_session, setup):
    for name in ("NIGHT_ANSWERS_ENABLED", "NIGHT_ANSWERS_URL", "NIGHT_ANSWERS_SECRET"):
        monkeypatch.delenv(name, raising=False)
    league, player, _ = setup
    event = make_night(db_session, league, recent(), checked_in=player)
    assert night_answers.feature_enabled() is False
    assert night_answers.access_state(db_session, player, event) == night_answers.DISABLED


def test_switch_alone_is_not_enough(monkeypatch):
    monkeypatch.setenv("NIGHT_ANSWERS_ENABLED", "1")
    monkeypatch.delenv("NIGHT_ANSWERS_URL", raising=False)
    assert night_answers.feature_enabled() is False
    monkeypatch.setenv("NIGHT_ANSWERS_URL", "ftp://quizarium.test/x")
    monkeypatch.setenv("NIGHT_ANSWERS_SECRET", SECRET)
    assert night_answers.feature_enabled() is False
    monkeypatch.setenv("NIGHT_ANSWERS_URL", "http://user:pw@quizarium.test/x")
    assert night_answers.feature_enabled() is False
    monkeypatch.setenv("NIGHT_ANSWERS_URL", BASE)
    assert night_answers.feature_enabled() is True


def test_results_webhook_secret_is_the_fallback(monkeypatch):
    monkeypatch.delenv("NIGHT_ANSWERS_SECRET", raising=False)
    monkeypatch.setenv("LEAGUELEDGER_RESULTS_WEBHOOK_SECRET", " first-secret , second-secret")
    assert night_answers.signing_secret() == "first-secret"
    monkeypatch.setenv("NIGHT_ANSWERS_SECRET", "own-secret")
    assert night_answers.signing_secret() == "own-secret"


def test_access_states(feature_on, db_session, setup):
    league, player, other = setup
    event = make_night(db_session, league, recent(), checked_in=player)
    assert night_answers.access_state(db_session, player, event) == night_answers.OK
    assert night_answers.access_state(db_session, other, event) == night_answers.NOT_CHECKED_IN
    assert night_answers.access_state(db_session, None, event) == night_answers.LOGIN


def test_typed_name_without_account_is_not_a_check_in(feature_on, db_session, setup):
    league, player, _ = setup
    event = make_night(db_session, league, recent())
    team = db_session.query(Team).filter_by(name="Quizzly Bears").one()
    db_session.add(EventPlayer(event_id=event.id, team_id=team.id, name="mara", name_key="mara", source="manual"))
    db_session.commit()
    assert night_answers.access_state(db_session, player, event) == night_answers.NOT_CHECKED_IN


def test_fourteen_day_window(feature_on, db_session, setup):
    league, player, _ = setup
    event = make_night(db_session, league, datetime(2027, 3, 4, 20, 0), checked_in=player)
    assert night_answers.access_state(db_session, player, event, now=datetime(2027, 3, 4, 23, 0)) == night_answers.OK
    # Day 14 after the night still counts, to its very end ...
    assert night_answers.access_state(db_session, player, event,
                                      now=datetime(2027, 3, 18, 23, 59)) == night_answers.OK
    assert night_answers.days_left(event, now=datetime(2027, 3, 18, 12, 0)) == 0
    # ... day 15 does not.
    assert night_answers.access_state(db_session, player, event,
                                      now=datetime(2027, 3, 19, 0, 0)) == night_answers.EXPIRED
    assert night_answers.days_left(event, now=datetime(2027, 3, 4, 21, 0)) == 14


def test_only_quizarium_nights_and_published_results(feature_on, db_session, setup):
    league, player, _ = setup
    manual = make_night(db_session, league, recent(), source="manual", external_id=None, checked_in=player)
    assert night_answers.access_state(db_session, player, manual) == night_answers.NOT_AVAILABLE
    draft = make_night(db_session, league, recent(), external_id="quizarium-kit-draft", status="draft",
                       checked_in=player)
    assert night_answers.access_state(db_session, player, draft) == night_answers.NOT_YET


# --------------------------------------------------------------------------- #
# Client
# --------------------------------------------------------------------------- #

def test_signed_request_and_parsing(feature_on, quizarium):
    answers = night_answers.fetch_night_answers(EXTERNAL_ID, "de")
    request = quizarium["calls"][0]
    assert str(request.url) == f"{BASE}/{EXTERNAL_ID}"
    timestamp = request.headers["X-LeagueLedger-Timestamp"]
    assert request.headers["X-LeagueLedger-Signature"] == compute_signature(
        SECRET, timestamp, f"night-answers:{EXTERNAL_ID}".encode())
    assert answers.title == "Rover-Quiz 117"
    assert [r.title for r in answers.rounds] == ["Allgemeinwissen", "Musik"]  # empty and broken rounds dropped
    first = answers.rounds[0].questions
    assert first[0].question == "Hauptstadt von Irland?" and first[0].accepted == ["Baile Átha Cliath"]
    assert first[1].bonus == 2
    english = night_answers.fetch_night_answers(EXTERNAL_ID, "en")
    assert english.rounds[0].title == "General knowledge"
    assert len(quizarium["calls"]) == 1  # the second language came from the cache


def test_cache_expires(feature_on, quizarium, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(night_answers.time, "monotonic", lambda: clock[0])
    night_answers.fetch_night_answers(EXTERNAL_ID)
    clock[0] += night_answers.CACHE_SECONDS + 1
    night_answers.fetch_night_answers(EXTERNAL_ID)
    assert len(quizarium["calls"]) == 2


def test_errors_are_reported_and_briefly_cached(feature_on, quizarium):
    quizarium["state"]["status"] = 404
    with pytest.raises(night_answers.NightAnswersUnavailable) as error:
        night_answers.fetch_night_answers(EXTERNAL_ID)
    assert error.value.reason == "status_404"
    with pytest.raises(night_answers.NightAnswersUnavailable):
        night_answers.fetch_night_answers(EXTERNAL_ID)
    assert len(quizarium["calls"]) == 1


def test_wrong_secret_is_rejected_by_quizarium(feature_on, quizarium, monkeypatch):
    monkeypatch.setenv("NIGHT_ANSWERS_SECRET", "not-the-shared-secret")
    with pytest.raises(night_answers.NightAnswersUnavailable) as error:
        night_answers.fetch_night_answers(EXTERNAL_ID)
    assert error.value.reason == "status_401"


def test_network_error(feature_on, monkeypatch):
    def broken(request):
        raise httpx.ConnectError("down")

    real_client = httpx.Client
    monkeypatch.setattr(night_answers.httpx, "Client",
                        lambda **kwargs: real_client(transport=httpx.MockTransport(broken), **kwargs))
    with pytest.raises(night_answers.NightAnswersUnavailable) as error:
        night_answers.fetch_night_answers(EXTERNAL_ID)
    assert error.value.reason == "network"


def test_invalid_payload_is_rejected():
    with pytest.raises(night_answers.NightAnswersUnavailable):
        night_answers.parse_answers({"rounds": "nope"})
    with pytest.raises(night_answers.NightAnswersUnavailable):
        night_answers.parse_answers(["not", "a", "dict"])


# --------------------------------------------------------------------------- #
# Pages
# --------------------------------------------------------------------------- #

def test_checked_in_player_sees_questions_and_answers(feature_on, quizarium, client, db_session, setup):
    league, player, _ = setup
    event = make_night(db_session, league, recent(), checked_in=player)
    login(client, player)
    night_page = client.get(f"/leaderboard/nights/{event.id}?lang=de").text
    assert "Fragen und Antworten ansehen" in night_page
    assert not quizarium["calls"]  # the night page itself never calls Quizarium
    page = client.get(f"/leaderboard/nights/{event.id}/answers?lang=de")
    assert page.status_code == 200
    assert "Hauptstadt von Irland?" in page.text and "Dublin" in page.text and "U2 — One" in page.text
    assert page.headers["cache-control"] == "private, no-store"
    assert "noindex" in page.headers["x-robots-tag"]


def test_other_players_get_a_hint_and_nothing_is_fetched(feature_on, quizarium, client, db_session, setup):
    league, player, other = setup
    event = make_night(db_session, league, recent(), checked_in=player)
    anonymous = client.get(f"/leaderboard/nights/{event.id}/answers?lang=de")
    assert anonymous.status_code == 200 and "Melde dich an" in anonymous.text
    assert "Dublin" not in anonymous.text
    login(client, other)
    page = client.get(f"/leaderboard/nights/{event.id}/answers?lang=de")
    assert "mit dem QR-Code am Tisch eingecheckt" in page.text and "Dublin" not in page.text
    assert "mit dem QR-Code am Tisch eingecheckt" in client.get(f"/leaderboard/nights/{event.id}?lang=de").text
    assert not quizarium["calls"]


def test_answers_page_after_fourteen_days(feature_on, quizarium, client, db_session, setup):
    league, player, _ = setup
    event = make_night(db_session, league, datetime.now() - timedelta(days=15), checked_in=player)
    login(client, player)
    page = client.get(f"/leaderboard/nights/{event.id}/answers?lang=de")
    assert "14 Tage lang verfügbar" in page.text and "Dublin" not in page.text
    assert not quizarium["calls"]


def test_answers_page_with_feature_off(monkeypatch, quizarium, client, db_session, setup):
    monkeypatch.delenv("NIGHT_ANSWERS_ENABLED", raising=False)
    league, player, _ = setup
    event = make_night(db_session, league, recent(), checked_in=player)
    login(client, player)
    page = client.get(f"/leaderboard/nights/{event.id}/answers?lang=de")
    assert page.status_code == 200 and "keine Fragen und Antworten" in page.text
    assert "Fragen und Antworten ansehen" not in client.get(f"/leaderboard/nights/{event.id}?lang=de").text
    assert not quizarium["calls"]


def test_quizarium_failure_shows_a_friendly_message(feature_on, quizarium, client, db_session, setup):
    quizarium["state"]["status"] = 503
    league, player, _ = setup
    event = make_night(db_session, league, recent(), checked_in=player)
    login(client, player)
    page = client.get(f"/leaderboard/nights/{event.id}/answers?lang=de")
    assert page.status_code == 200 and "konnten gerade nicht geladen werden" in page.text


def test_draft_night_answers_do_not_exist_for_the_public(feature_on, quizarium, client, db_session, setup):
    league, player, _ = setup
    event = make_night(db_session, league, recent(), status="draft", checked_in=player)
    login(client, player)
    assert client.get(f"/leaderboard/nights/{event.id}/answers").status_code == 404
    assert client.get("/leaderboard/nights/999999/answers").status_code == 404
