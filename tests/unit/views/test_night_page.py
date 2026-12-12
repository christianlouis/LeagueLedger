#!/usr/bin/env python3
from datetime import date, datetime

import pytest

from app.models import Event, League, Season, User
from app.night_report import share_text
from app.quiz_results import ResultRow, replace_results


@pytest.fixture()
def rover(db_session):
    league = League(name="Irish Rover", slug="irish-rover", is_active=True, result_rounds=2)
    db_session.add(league)
    db_session.commit()
    db_session.add(Season(league_id=league.id, name="Saison 2027", start_date=date(2027, 1, 1),
                          end_date=date(2027, 12, 31)))
    db_session.commit()
    return league


def night(db_session, league, day, rows, status="published", qm="Dirk"):
    event = Event(name="Pub Quiz", league_id=league.id, location="Irish Rover", source="manual",
                  event_date=datetime(2027, 1, day, 19), quizmaster_name=qm, status=status)
    db_session.add(event)
    db_session.flush()
    replace_results(db_session, event, league, [
        ResultRow(name, None, round_scores=rounds, tiebreak=tb) for name, rounds, tb in rows])
    db_session.commit()
    return event


def test_night_page_shows_rounds_movement_and_share_text(client, db_session, rover):
    night(db_session, rover, 7, [("Quizzly Bears", [9, 9], None), ("Pub Fiction", [8, 8], None),
                                 ("Brainiacs", [5, 5], None)])
    second = night(db_session, rover, 21, [("Pub Fiction", [10, 10], None), ("Quizzly Bears", [5, 5], 3),
                                           ("Brainiacs", [6, 4], 9), ("Newbies", [1, 1], None)])
    page = client.get(f"/leaderboard/nights/{second.id}?lang=de")
    assert page.status_code == 200
    text = page.text
    assert "Pub Fiction" in text and "R2" in text
    assert "▲1" in text   # Pub Fiction moves from 2nd to 1st
    assert "neu" in text  # Newbies enter the table
    assert "🥇 Pub Fiction (20 Punkte)" in text
    assert "mit Dirk" in text
    assert "wa.me/?text=" in text


def test_draft_night_is_hidden_from_the_public(client, db_session, rover):
    draft = night(db_session, rover, 7, [("Quizzly Bears", [9, 9], None)], status="draft")
    assert client.get(f"/leaderboard/nights/{draft.id}").status_code == 404
    admin = User(username="c", email="c@example.com", is_admin=True)
    db_session.add(admin)
    db_session.commit()
    client.get(f"/_test/login/{admin.id}")
    assert client.get(f"/leaderboard/nights/{draft.id}").status_code == 200


def test_share_text_lists_top_three_with_ties():
    class FakeEvent:
        name = "Pub Quiz"
        location = "Irish Rover"
        quizmaster_name = None
        event_date = datetime(2027, 1, 7, 19)

    rows = [{"placement": 1, "team": "A", "quiz_points": 40}, {"placement": 2, "team": "B", "quiz_points": 35},
            {"placement": 2, "team": "C", "quiz_points": 35}, {"placement": 4, "team": "D", "quiz_points": 30}]
    text = share_text(FakeEvent(), rows, "https://x/n/1", lang="en")
    assert text.splitlines() == ["🍀 Pub Quiz @ Irish Rover, 07.01.2027", "🥇 A (40 points)", "🥈 B (35 points)",
                                 "🥈 C (35 points)", "Results & table: https://x/n/1"]


def test_two_nights_on_the_same_day_keep_their_own_movement(db_session, rover):
    from app.models import Team
    from app.night_report import table_movement

    night(db_session, rover, 7, [("Quizzly Bears", [9, 9], None), ("Pub Fiction", [8, 8], None)])
    early = night(db_session, rover, 21, [("Pub Fiction", [10, 10], None), ("Quizzly Bears", [5, 5], None)])
    late = Event(name="Late Quiz", league_id=rover.id, location="Other Pub", source="manual",
                 event_date=datetime(2027, 1, 21, 21), status="published")
    db_session.add(late)
    db_session.flush()
    replace_results(db_session, late, rover, [ResultRow("Latecomers", None, round_scores=[10, 10])])
    db_session.commit()
    latecomers = db_session.query(Team).filter_by(name="Latecomers").one().id
    assert latecomers not in table_movement(db_session, early)["teams"]
    assert table_movement(db_session, late)["teams"][latecomers]["change"] is None


def test_night_outside_every_season_gets_no_season_label(db_session, rover):
    from app.night_report import table_movement

    night(db_session, rover, 7, [("Quizzly Bears", [9, 9], None)])
    outside = Event(name="Pub Quiz", league_id=rover.id, location="Irish Rover", source="manual",
                    event_date=datetime(2028, 1, 6, 19), status="published")
    db_session.add(outside)
    db_session.flush()
    replace_results(db_session, outside, rover, [ResultRow("Pub Fiction", None, round_scores=[5, 5])])
    db_session.commit()
    movement = table_movement(db_session, outside)
    assert movement["season"] is None
    assert len(movement["teams"]) == 2  # all-time table: both teams


def test_after_snapshot_counts_qr_points_of_this_night_only(db_session, rover):
    from datetime import timedelta

    from app.models import QRCode, QRRedemption, Team

    first = night(db_session, rover, 7, [("Quizzly Bears", [5, 5], None), ("Pub Fiction", [5, 5], None)])
    rover.qr_points_tiebreaker = True
    nxt = night(db_session, rover, 21, [("Quizzly Bears", [1, 1], None)])
    bears = db_session.query(Team).filter_by(name="Quizzly Bears").one()
    fiction = db_session.query(Team).filter_by(name="Pub Fiction").one()
    code_a, code_b = QRCode(code="a", points=3, league_id=rover.id), QRCode(code="b", points=9, league_id=rover.id)
    db_session.add_all([code_a, code_b])
    db_session.flush()
    db_session.add(QRRedemption(qr_code_id=code_a.id, code="a", team_id=fiction.id, points=3, league_id=rover.id,
                                redeemed_at=first.event_date + timedelta(hours=2)))
    db_session.add(QRRedemption(qr_code_id=code_b.id, code="b", team_id=bears.id, points=9, league_id=rover.id,
                                redeemed_at=nxt.event_date + timedelta(hours=2)))
    db_session.commit()
    from app.quiz_results import league_standings
    after = {e["id"]: e for e in league_standings(db_session, rover.id, around_event=first)}
    assert after[fiction.id]["qr_points"] == 3
    assert after[bears.id]["qr_points"] == 0


def test_round_comparison_averages_each_round_and_skips_missing_values():
    from app.night_report import round_comparison

    rows = [{"rounds": [9, 6], "quiz_points": 15}, {"rounds": [5, 4], "quiz_points": 9},
            {"rounds": [4, None], "quiz_points": 4}, {"rounds": [], "quiz_points": 7}]
    comparison = round_comparison(rows, 2)
    assert comparison == {"rounds": [6, 5], "points": 9.33, "teams": 3}
    assert rows[0]["round_diffs"] == [3, 1] and rows[0]["points_diff"] == 5.67
    assert rows[2]["round_diffs"] == [-2, None]
    # A team without round scores is neither averaged nor compared.
    assert rows[3]["round_diffs"] == [None, None] and rows[3]["points_diff"] is None
    assert round_comparison(rows, 0) is None


def test_night_page_shows_round_averages_and_comparison(client, db_session, rover):
    event = night(db_session, rover, 7, [("Quizzly Bears", [9, 6], None), ("Pub Fiction", [5, 4], None),
                                         ("Brainiacs", [4, 5], None)])
    text = client.get(f"/leaderboard/nights/{event.id}?lang=de").text
    assert "Schnitt" in text and "ggü. Schnitt" in text
    assert "+3 im Vergleich zum Schnitt" in text   # Quizzly Bears, round 1 (9 vs. 6)
    assert "-2 im Vergleich zum Schnitt" in text   # Brainiacs, round 1 (4 vs. 6)
    assert ">+4<" in text                          # Quizzly Bears total 15 vs. 11
    assert "aller 3 Teams" in text
    # The questions box stays hidden while the feature is off.
    assert "Fragen und Antworten" not in text


def test_night_without_round_scores_shows_no_average_row(client, db_session, rover):
    event = Event(name="Pub Quiz", league_id=rover.id, location="Irish Rover", source="manual",
                  event_date=datetime(2027, 1, 7, 19), status="published")
    db_session.add(event)
    db_session.flush()
    replace_results(db_session, event, rover, [ResultRow("Quizzly Bears", 12), ResultRow("Pub Fiction", 8)])
    db_session.commit()
    text = client.get(f"/leaderboard/nights/{event.id}?lang=de").text
    assert "ggü. Schnitt" not in text and "Quizzly Bears" in text
