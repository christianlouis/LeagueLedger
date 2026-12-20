#!/usr/bin/env python3
import re
from datetime import date

import pytest

from app.models import Event, EventResult, League, LeagueQuizmaster, Team, User


@pytest.fixture()
def setup(db_session):
    rover = League(name="Irish Rover", slug="irish-rover", is_active=True)
    other = League(name="Other League", slug="other", is_active=True)
    qm = User(username="anna", email="anna@example.com", first_name="Anna")
    outsider = User(username="bob", email="bob@example.com")
    db_session.add_all([rover, other, qm, outsider])
    db_session.commit()
    db_session.add(LeagueQuizmaster(league_id=rover.id, user_id=qm.id, venue="Irish Rover"))
    db_session.add(Team(name="Quizzly Bears", league_id=rover.id))
    db_session.commit()
    return {"rover": rover, "other": other, "qm": qm, "outsider": outsider}


def login(client, user):
    client.get(f"/_test/login/{user.id}")


def form_token(client, url="/quizmaster/results/new"):
    page = client.get(url)
    assert page.status_code == 200, page.text
    return re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1), page


def submission(token, league, **overrides):
    data = {
        "csrf_token": token,
        "league_id": str(league.id),
        "venue": "Irish Rover",
        "name": "Pub Quiz",
        "event_date": date.today().isoformat(),
        "quizmaster_name": "Anna",
        "team_name": ["Quizzly Bears", "New Team", ""],
        "points": ["10", "7,5", ""],
    }
    data.update(overrides)
    return data


def test_anonymous_user_redirected_to_login(client):
    response = client.get("/quizmaster/results/new", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"].startswith("/auth/login")


def test_non_quizmaster_sees_hint(client, setup):
    login(client, setup["outsider"])
    response = client.get("/quizmaster/")
    assert response.status_code == 403
    assert "quizmaster" in response.text.lower()


def test_quizmaster_enters_results(client, db_session, setup):
    login(client, setup["qm"])
    token, page = form_token(client)
    assert 'value="Irish Rover" readonly' in page.text
    assert "Quizzly Bears" in page.text  # team suggestions

    response = client.post("/quizmaster/results/new", data=submission(token, setup["rover"]),
                           follow_redirects=False)

    assert response.status_code == 303, response.text
    event = db_session.query(Event).one()
    assert event.source == "manual"
    assert event.quizmaster_id == setup["qm"].id
    results = db_session.query(EventResult).order_by(EventResult.rank).all()
    assert [(r.team.name, r.points, r.rank) for r in results] == [
        ("Quizzly Bears", 10.0, 1), ("New Team", 7.5, 2)
    ]
    assert db_session.query(Team).filter(Team.league_id == setup["rover"].id).count() == 2


def test_missing_csrf_token_rejected(client, db_session, setup):
    login(client, setup["qm"])
    form_token(client)
    data = submission("forged", setup["rover"])

    response = client.post("/quizmaster/results/new", data=data)

    assert response.status_code == 403
    assert db_session.query(Event).count() == 0


def test_quizmaster_cannot_post_for_other_venue_or_league(client, db_session, setup):
    login(client, setup["qm"])
    token, _ = form_token(client)

    other_venue = client.post("/quizmaster/results/new",
                              data=submission(token, setup["rover"], venue="Somewhere Else"))
    other_league = client.post("/quizmaster/results/new", data=submission(token, setup["other"]))

    assert other_venue.status_code == 403
    assert other_league.status_code == 403
    assert db_session.query(Event).count() == 0


def test_validation_errors_keep_input(client, db_session, setup):
    login(client, setup["qm"])
    token, _ = form_token(client)

    response = client.post("/quizmaster/results/new", data=submission(
        token, setup["rover"], team_name=["A", "a"], points=["1", "2"], rank=["", ""]))

    assert response.status_code == 400
    assert 'value="A"' in response.text
    assert db_session.query(Event).count() == 0


def test_quizmaster_edits_own_event(client, db_session, setup):
    login(client, setup["qm"])
    token, _ = form_token(client)
    client.post("/quizmaster/results/new", data=submission(token, setup["rover"]))
    event = db_session.query(Event).one()

    edit_url = f"/quizmaster/events/{event.id}/edit"
    token, page = form_token(client, edit_url)
    assert 'value="7.5"' in page.text
    response = client.post(edit_url, data=submission(
        token, setup["rover"], team_name=["Quizzly Bears"], points=["3"], rank=["1"]), follow_redirects=False)

    assert response.status_code == 303
    db_session.expire_all()
    assert [(r.team.name, r.points) for r in db_session.query(EventResult)] == [("Quizzly Bears", 3.0)]


def test_edit_keeps_saved_round_layout_after_league_change(client, db_session, setup):
    setup["rover"].result_rounds = 2
    db_session.commit()
    login(client, setup["qm"])
    token, _ = form_token(client)
    client.post("/quizmaster/results/new", data=submission(
        token, setup["rover"], team_name=["Quizzly Bears"], points=[""], round_1=["4"], round_2=["5"]))
    event = db_session.query(Event).one()
    setup["rover"].result_rounds = 0
    db_session.commit()

    edit_url = f"/quizmaster/events/{event.id}/edit"
    token, page = form_token(client, edit_url)
    assert 'name="round_2"' in page.text
    response = client.post(edit_url, data=submission(
        token, setup["rover"], team_name=["Quizzly Bears"], points=["9"], round_1=["4"], round_2=["5"]),
        follow_redirects=False)
    assert response.status_code == 303
    db_session.expire_all()
    result = db_session.query(EventResult).one()
    assert result.round_scores == [4, 5] and result.points == 9


def test_other_user_cannot_edit_event(client, db_session, setup):
    event = Event(name="Quiz", league_id=setup["rover"].id, location="Irish Rover",
                  event_date=date.today(), source="manual", quizmaster_id=setup["qm"].id)
    db_session.add(event)
    db_session.commit()
    login(client, setup["outsider"])

    response = client.get(f"/quizmaster/events/{event.id}/edit", follow_redirects=False)
    assert response.status_code == 303


def test_form_renders_in_german_and_english(client, setup):
    login(client, setup["qm"])
    assert "Ergebnisse veröffentlichen" in client.get("/quizmaster/results/new?lang=de").text
    assert "Publish results" in client.get("/quizmaster/results/new?lang=en").text


# --- Score sheet mode, estimate tie-break, drafts -------------------------------

def _rover_score_sheet(db_session, setup, rounds=6):
    setup["rover"].result_rounds = rounds
    db_session.commit()


def test_score_sheet_mode_shows_round_columns(client, db_session, setup):
    _rover_score_sheet(db_session, setup)
    login(client, setup["qm"])
    _, page = form_token(client)
    assert 'name="round_6"' in page.text
    assert 'name="round_7"' not in page.text
    assert 'name="tiebreak"' in page.text


def test_score_sheet_rounds_add_up_and_are_stored(client, db_session, setup):
    _rover_score_sheet(db_session, setup, rounds=3)
    login(client, setup["qm"])
    token, _ = form_token(client)
    data = submission(token, setup["rover"], team_name=["Quizzly Bears", "New Team"], points=["", ""],
                      round_1=["5", "4"], round_2=["6", "3,5"], round_3=["7", "8"])
    response = client.post("/quizmaster/results/new", data=data, follow_redirects=False)
    assert response.status_code == 303, response.text
    results = db_session.query(EventResult).order_by(EventResult.rank).all()
    assert [(r.team.name, r.points, r.round_scores) for r in results] == [
        ("Quizzly Bears", 18.0, [5, 6, 7]), ("New Team", 15.5, [4, 3.5, 8])
    ]


def test_score_sheet_total_mismatch_is_refused(client, db_session, setup):
    _rover_score_sheet(db_session, setup, rounds=2)
    login(client, setup["qm"])
    token, _ = form_token(client)
    data = submission(token, setup["rover"], team_name=["Quizzly Bears"], points=["12"],
                      round_1=["5"], round_2=["6"])
    response = client.post("/quizmaster/results/new?lang=en", data=data, follow_redirects=False)
    assert response.status_code == 400
    assert "do not add up" in response.text
    assert db_session.query(Event).count() == 0


def test_estimate_breaks_tie_on_points(client, db_session, setup):
    login(client, setup["qm"])
    token, _ = form_token(client)
    data = submission(token, setup["rover"], team_name=["Quizzly Bears", "New Team", "Third"],
                      points=["30", "30", "30"], tiebreak=["120", "15", ""])
    response = client.post("/quizmaster/results/new", data=data, follow_redirects=False)
    assert response.status_code == 303, response.text
    ranks = {r.team.name: r.rank for r in db_session.query(EventResult).all()}
    assert ranks == {"New Team": 1, "Quizzly Bears": 2, "Third": 3}


def test_draft_stays_out_of_standings_until_published(client, db_session, setup):
    from app.quiz_results import league_standings

    login(client, setup["qm"])
    token, _ = form_token(client)
    response = client.post("/quizmaster/results/new",
                           data=submission(token, setup["rover"], action="draft"), follow_redirects=False)
    assert response.status_code == 303, response.text
    event = db_session.query(Event).one()
    assert event.status == "draft"
    assert all(entry["league_points"] == 0 for entry in league_standings(db_session, setup["rover"].id))
    home = client.get("/quizmaster/")
    assert "Entwurf" in home.text and f"/quizmaster/events/{event.id}/edit" in home.text

    token, _ = form_token(client, f"/quizmaster/events/{event.id}/edit")
    response = client.post(f"/quizmaster/events/{event.id}/edit",
                           data=submission(token, setup["rover"], action="publish"), follow_redirects=False)
    assert response.status_code == 303, response.text
    db_session.expire_all()
    assert db_session.get(Event, event.id).status == "published"
    table = {entry["name"]: entry["league_points"] for entry in league_standings(db_session, setup["rover"].id)}
    assert table == {"Quizzly Bears": 10, "New Team": 8}


# --- Look-alike team names and merging ----------------------------------------

def test_lookalike_team_name_asks_before_creating(client, db_session, setup):
    login(client, setup["qm"])
    token, _ = form_token(client)
    data = submission(token, setup["rover"], team_name=["Quizly Bears"], points=["10"])
    response = client.post("/quizmaster/results/new?lang=en", data=data, follow_redirects=False)
    assert response.status_code == 200
    assert "looks like: Quizzly Bears" in response.text
    assert db_session.query(Event).count() == 0

    data["confirm_new"] = "1"
    response = client.post("/quizmaster/results/new", data=data, follow_redirects=False)
    assert response.status_code == 303
    assert db_session.query(Team).filter_by(name="Quizly Bears").count() == 1


def test_admin_merges_teams_from_teams_page(client, db_session, setup):
    admin = User(username="christian", email="c@example.com", is_admin=True)
    dup = Team(name="Quizzly Bärs", league_id=setup["rover"].id)
    db_session.add_all([admin, dup])
    db_session.commit()
    login(client, admin)
    token, page = form_token(client, f"/quizmaster/teams?league_id={setup['rover'].id}&lang=en")
    assert "Possible duplicates" in page.text
    keep = db_session.query(Team).filter_by(name="Quizzly Bears").one()
    response = client.post("/quizmaster/teams/merge",
                           data={"csrf_token": token, "source_id": str(dup.id), "target_id": str(keep.id)},
                           follow_redirects=False)
    assert response.status_code == 303
    db_session.expire_all()
    assert db_session.query(Team).filter_by(league_id=setup["rover"].id).count() == 1


def test_merge_race_returns_conflict_instead_of_500(client, db_session, setup, monkeypatch):
    from sqlalchemy.exc import IntegrityError

    from app.views import quizmaster as quizmaster_view

    def racing_merge(db, source, target):
        raise IntegrityError("INSERT", {}, Exception("duplicate key"))

    monkeypatch.setattr(quizmaster_view, "merge_teams", racing_merge)
    admin = User(username="christian", email="c@example.com", is_admin=True)
    dup = Team(name="Quizzly Bärs", league_id=setup["rover"].id)
    db_session.add_all([admin, dup])
    db_session.commit()
    login(client, admin)
    token, _ = form_token(client, f"/quizmaster/teams?league_id={setup['rover'].id}&lang=en")
    keep = db_session.query(Team).filter_by(name="Quizzly Bears").one()
    response = client.post("/quizmaster/teams/merge?lang=en",
                           data={"csrf_token": token, "source_id": str(dup.id), "target_id": str(keep.id)},
                           follow_redirects=False)
    assert response.status_code == 409
    assert "The teams changed while merging" in response.text
    db_session.expire_all()
    assert db_session.query(Team).filter_by(league_id=setup["rover"].id).count() == 2


def test_quizmaster_without_admin_cannot_merge(client, db_session, setup):
    login(client, setup["qm"])
    response = client.get(f"/quizmaster/teams?league_id={setup['rover'].id}", follow_redirects=False)
    assert response.status_code == 303


def test_home_leads_with_the_next_step(client, db_session, setup):
    """Quizmaster home (UX guide): empty state explains the first night, a draft asks to be finished."""
    login(client, setup["qm"])
    empty = client.get("/quizmaster/")
    assert 'id="first-night"' in empty.text and "Erste Ergebnisse eintragen" in empty.text
    assert 'id="next-step"' not in empty.text

    token, _ = form_token(client)
    saved = client.post("/quizmaster/results/new", data=submission(token, setup["rover"], action="draft"))
    assert "Entwurf gespeichert, noch nicht öffentlich." in saved.text
    assert "Die Tabelle ist aktuell" not in saved.text
    event = db_session.query(Event).one()
    assert 'id="next-step"' in saved.text and f"/quizmaster/events/{event.id}/edit" in saved.text

    token, _ = form_token(client, f"/quizmaster/events/{event.id}/edit")
    published = client.post(f"/quizmaster/events/{event.id}/edit", data=submission(token, setup["rover"]))
    assert "Ergebnisse sind veröffentlicht." in published.text and "Abend teilen" in published.text
    assert 'id="next-step"' not in published.text


def test_new_results_form_remembers_league_and_venue(client, db_session, setup):
    """With rights for every venue the form opens on the last league and venue (UX guide, principle 9)."""
    qm = setup["qm"]
    db_session.add(LeagueQuizmaster(league_id=setup["other"].id, user_id=qm.id, venue=None))
    db_session.add(Event(name="Pub Quiz", league_id=setup["other"].id, location="The Other Pub",
                         event_date=date(2026, 1, 8), quizmaster_id=qm.id, source="manual", status="published"))
    db_session.commit()
    login(client, qm)
    _, page = form_token(client)
    assert re.search(rf'<option value="{setup["other"].id}"\s+selected', page.text)
    assert 'name="venue" value="The Other Pub"' in page.text
    _, page = form_token(client, f"/quizmaster/results/new?league_id={setup['rover'].id}")
    assert 'value="Irish Rover" readonly' in page.text


def test_sending_the_same_results_twice_keeps_one_night(client, db_session, setup):
    """Double tap / retry on "Publish": the second post lands on the first night (UX guide, principle 7)."""
    login(client, setup["qm"])
    token, page = form_token(client)
    assert "onchange=" not in page.text  # inline handlers are blocked by the CSP
    assert "js/results-form.js" in page.text and "data-busy-label" in page.text
    first = client.post("/quizmaster/results/new", data=submission(token, setup["rover"]), follow_redirects=False)
    again = client.post("/quizmaster/results/new", data=submission(token, setup["rover"], confirm_new="1"),
                        follow_redirects=False)
    assert first.status_code == again.status_code == 303
    assert first.headers["location"] == again.headers["location"]
    assert db_session.query(Event).count() == 1
    assert db_session.query(EventResult).count() == 2

    # Different points on the same day and venue are a second quiz, not a repeat.
    other = client.post("/quizmaster/results/new",
                        data=submission(token, setup["rover"], points=["3", "4", ""], confirm_new="1"),
                        follow_redirects=False)
    assert other.status_code == 303 and other.headers["location"] != first.headers["location"]
    assert db_session.query(Event).count() == 2


def test_publish_after_draft_of_the_same_form_publishes_that_draft(client, db_session, setup):
    """Draft first, then "Publish" on the same data: one night, and it really is published."""
    login(client, setup["qm"])
    token, _ = form_token(client)
    draft = client.post("/quizmaster/results/new",
                        data=submission(token, setup["rover"], action="draft", confirm_new="1"),
                        follow_redirects=False)
    assert draft.status_code == 303
    assert db_session.query(Event).one().status == "draft"
    published = client.post("/quizmaster/results/new",
                            data=submission(token, setup["rover"], action="publish", confirm_new="1"),
                            follow_redirects=False)
    assert published.status_code == 303
    assert published.headers["location"] == draft.headers["location"]
    db_session.expire_all()
    night = db_session.query(Event).one()
    assert night.status == "published"
    assert db_session.query(EventResult).count() == 2
    # A repeated "Draft" tap after publishing does not take the night back.
    again = client.post("/quizmaster/results/new",
                        data=submission(token, setup["rover"], action="draft", confirm_new="1"),
                        follow_redirects=False)
    assert again.status_code == 303
    db_session.expire_all()
    assert db_session.query(Event).one().status == "published"


def test_results_form_puts_the_table_first_on_the_phone(client, setup):
    """UX findings 4 and 12: details folded once filled, a way to drop a row, a save bar in reach."""
    login(client, setup["qm"])
    _, page = form_token(client)
    assert 'name="name" value="Quizabend"' in page.text  # German default name, not "Pub Quiz"
    assert re.search(r'<details id="night-details"[^>]*>', page.text).group(0).find(" open") == -1
    assert 'class="remove-row' in page.text and "Team entfernen" in page.text
    assert "sticky bottom-0" in page.text
    _, english = form_token(client, "/quizmaster/results/new?lang=en")
    assert 'name="name" value="Quiz night"' in english.text


def test_results_form_opens_the_details_when_something_is_missing(client, setup):
    login(client, setup["qm"])
    token, _ = form_token(client)
    response = client.post("/quizmaster/results/new", data=submission(token, setup["rover"], name=""))
    assert response.status_code == 400
    assert re.search(r'<details id="night-details"[^>]*\bopen\b', response.text)


def test_after_publishing_the_next_steps_are_share_and_winner_cards(client, db_session, setup):
    login(client, setup["qm"])
    token, _ = form_token(client)
    response = client.post("/quizmaster/results/new", data=submission(token, setup["rover"], confirm_new="1"),
                           follow_redirects=False)
    page = client.get(response.headers["location"])
    assert "Abend teilen" in page.text
    night = db_session.query(Event).one()
    assert f'action="/quizmaster/events/{night.id}/winner-cards" target="_blank" id="saved-winner-cards"' in page.text
