#!/usr/bin/env python3
"""Score sheet photo -> result form draft (issue #223). The Claude API is mocked."""
import base64
import io
import json
import re
from datetime import date, datetime
from types import SimpleNamespace

import pytest
from PIL import Image

from app import score_sheet_scan
from app.models import Event, EventResult, League, LeagueQuizmaster, Team, TeamAlias, User
from app.team_merge import name_key
from app.utils.rate_limit import RateLimiter


class FakeMessages:
    def __init__(self, answer=None, error=None, stop_reason="end_turn"):
        self.answer = answer
        self.error = error
        self.stop_reason = stop_reason
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        text = self.answer if isinstance(self.answer, str) else json.dumps(self.answer)
        return SimpleNamespace(stop_reason=self.stop_reason, content=[SimpleNamespace(type="text", text=text)])


def row(name, scores, total=None, tiebreak=None, conf="high", score_conf=None, total_conf="high"):
    return {
        "team_name": name, "team_name_confidence": conf,
        "scores": scores, "scores_confidence": score_conf or ["high"] * len(scores),
        "total": total, "total_confidence": total_conf,
        "tiebreak": tiebreak, "tiebreak_confidence": "high",
    }


@pytest.fixture()
def fake_api(monkeypatch):
    messages = FakeMessages(answer={"rows": []})
    monkeypatch.setattr(score_sheet_scan, "_client", lambda: SimpleNamespace(messages=messages))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.delenv("SCORE_SHEET_MODEL", raising=False)
    monkeypatch.setattr(score_sheet_scan, "scan_limiter", RateLimiter(max_requests=10, window_seconds=3600))
    return messages


@pytest.fixture()
def setup(db_session):
    rover = League(name="Irish Rover", slug="irish-rover", is_active=True, result_rounds=6)
    other = League(name="Other League", slug="other", is_active=True, result_rounds=6)
    qm = User(username="anna", email="anna@example.com", first_name="Anna")
    other_qm = User(username="olga", email="olga@example.com")
    db_session.add_all([rover, other, qm, other_qm])
    db_session.commit()
    db_session.add(LeagueQuizmaster(league_id=rover.id, user_id=qm.id, venue="Irish Rover"))
    db_session.add(LeagueQuizmaster(league_id=other.id, user_id=other_qm.id, venue="Elsewhere"))
    bears = Team(name="Quizzly Bears", league_id=rover.id)
    db_session.add_all([bears, Team(name="Brainstormers", league_id=rover.id)])
    db_session.commit()
    db_session.add(TeamAlias(league_id=rover.id, team_id=bears.id, name="Die Quizbären",
                             name_key=name_key("Die Quizbären")))
    db_session.commit()
    return {"rover": rover, "other": other, "qm": qm, "other_qm": other_qm}


def login(client, user):
    client.get(f"/_test/login/{user.id}")


def photo_bytes(fmt="JPEG", size=(1200, 900), exif=True):
    image = Image.new("RGB", size, "white")
    out = io.BytesIO()
    if exif and fmt == "JPEG":
        data = Image.Exif()
        data[0x010F] = "SecretPhoneMaker"  # Make
        data[0x0112] = 6  # Orientation: rotate 90 degrees
        image.save(out, format=fmt, exif=data)
    else:
        image.save(out, format=fmt)
    return out.getvalue()


def token_for(client, url="/quizmaster/results/new"):
    page = client.get(url)
    assert page.status_code == 200, page.text
    return re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1), page


def scan_post(client, token, league, *, url="/quizmaster/results/scan", photo=None, venue="Irish Rover",
              content_type="image/jpeg"):
    data = {"csrf_token": token, "league_id": str(league.id), "venue": venue, "name": "Pub Quiz",
            "event_date": date.today().isoformat(), "quizmaster_name": "Anna", "quiz_set": ""}
    files = {"sheet_photo": ("sheet.jpg", photo if photo is not None else photo_bytes(), content_type)}
    return client.post(url, data=data, files=files, follow_redirects=False)


def test_scan_hidden_and_disabled_without_api_key(client, db_session, setup, monkeypatch):
    messages = FakeMessages(answer={"rows": [row("Quizzly Bears", [1, 2, 3, 4, 5, 6])]})
    monkeypatch.setattr(score_sheet_scan, "_client", lambda: SimpleNamespace(messages=messages))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    login(client, setup["qm"])
    token, page = token_for(client)
    assert 'id="scan-form"' not in page.text

    response = scan_post(client, token, setup["rover"])

    assert response.status_code == 200
    assert 'id="scan-error"' in response.text
    assert "nicht verfügbar" in response.text  # friendly German message, form still there
    assert 'id="results-form"' in response.text
    assert messages.calls == []


def test_scan_form_offers_camera_upload(client, setup, fake_api):
    login(client, setup["qm"])
    _, page = token_for(client)
    assert 'id="scan-form"' in page.text
    assert 'accept="image/*" capture="environment"' in page.text
    assert 'enctype="multipart/form-data"' in page.text


def test_scan_prefills_form_without_saving(client, db_session, setup, fake_api, monkeypatch):
    monkeypatch.setenv("SCORE_SHEET_MODEL", "claude-test-model")
    fake_api.answer = {"rows": [
        row("quizzly bears", [8, 7, 9, 6, 10, 5], total=45, tiebreak=12),          # exact match by name key
        row("Die Quizbären", [5, 5, 5, 5, 5, 5], total=30),                          # alias of Quizzly Bears
        row("Pub Pirates", [6, 6, 6, 6, 6, 6], total=40),                            # new team, sum mismatch
        row("Brainstormers", [7.5, 7, 7, 7, 7, 7], score_conf=["low"] + ["high"] * 5),  # unsure first round
        row("", [None, None, None, None, None, None]),                               # empty printed row
    ]}
    login(client, setup["qm"])
    token, _ = token_for(client)

    response = scan_post(client, token, setup["rover"])

    assert response.status_code == 200, response.text
    assert 'id="scan-notice"' in response.text
    assert db_session.query(Event).count() == 0  # nothing saved, nothing published
    assert db_session.query(EventResult).count() == 0
    assert db_session.query(Team).count() == 2  # no team created by the scan
    names = re.findall(r'name="team_name" value="([^"]*)"', response.text)
    assert names[:4] == ["Quizzly Bears", "Quizzly Bears", "Pub Pirates", "Brainstormers"]
    totals = re.findall(r'name="points" value="([^"]*)"', response.text)
    assert totals[:4] == ["45", "30", "40", "42.5"]
    flags = re.findall(r'name="scan_flags" value="([^"]*)"', response.text)
    assert flags[0] == ""
    assert "name" in flags[1]  # same team twice on the sheet
    assert set(flags[2].split(",")) >= {"name", "new", "total", "r1", "r6"}
    assert flags[3] == "r1"
    assert response.text.count("scan-uncertain ") >= 10
    assert "neues Team" in response.text
    # Publish/draft buttons are the existing ones; the scan button posts elsewhere.
    assert 'value="publish"' in response.text and 'value="draft"' in response.text

    call = fake_api.calls[0]
    assert call["model"] == "claude-test-model"
    assert call["output_config"]["format"]["type"] == "json_schema"
    image_block = call["messages"][0]["content"][0]
    assert image_block["source"]["media_type"] == "image/jpeg"
    sent = Image.open(io.BytesIO(base64.b64decode(image_block["source"]["data"])))
    assert sent.size == (900, 1200)  # rotated upright per EXIF
    assert not sent.getexif()  # EXIF stripped
    assert b"SecretPhoneMaker" not in base64.b64decode(image_block["source"]["data"])


def test_scan_then_publish_uses_existing_flow(client, db_session, setup, fake_api):
    fake_api.answer = {"rows": [row("Quizzly Bears", [8, 7, 9, 6, 10, 5], total=45)]}
    login(client, setup["qm"])
    token, _ = token_for(client)
    scan_post(client, token, setup["rover"])
    assert db_session.query(Event).count() == 0

    data = {"csrf_token": token, "league_id": str(setup["rover"].id), "venue": "Irish Rover",
            "name": "Pub Quiz", "event_date": date.today().isoformat(), "quizmaster_name": "Anna",
            "action": "draft", "team_name": ["Quizzly Bears"], "points": ["45"], "tiebreak": [""],
            "players": [""], "scan_flags": [""],
            **{f"round_{n}": [str(v)] for n, v in enumerate([8, 7, 9, 6, 10, 5], start=1)}}
    response = client.post("/quizmaster/results/new", data=data, follow_redirects=False)

    assert response.status_code == 303, response.text
    event = db_session.query(Event).one()
    assert event.status == "draft"


def test_flags_survive_a_rerender(client, setup, fake_api):
    login(client, setup["qm"])
    token, _ = token_for(client)
    data = {"csrf_token": token, "league_id": str(setup["rover"].id), "venue": "Irish Rover",
            "name": "Pub Quiz", "event_date": date.today().isoformat(), "action": "publish",
            "team_name": ["Quizzly Beers"], "points": ["3"], "scan_flags": ["name,new,bogus"],
            **{f"round_{n}": ["1" if n < 4 else "0"] for n in range(1, 7)}}
    response = client.post("/quizmaster/results/new", data=data)
    assert response.status_code == 200  # look-alike warning
    assert 'name="scan_flags" value="name,new"' in response.text
    assert "scan-uncertain" in response.text


def test_scan_for_foreign_league_is_denied(client, db_session, setup, fake_api):
    login(client, setup["qm"])
    token, _ = token_for(client)

    other_league = scan_post(client, token, setup["other"], venue="Elsewhere")
    other_venue = scan_post(client, token, setup["rover"], venue="Somewhere Else")

    assert other_league.status_code == 403
    assert other_venue.status_code == 403
    assert fake_api.calls == []


def test_scan_of_foreign_night_is_denied(client, db_session, setup, fake_api):
    event = Event(name="Quiz", league_id=setup["other"].id, location="Elsewhere", source="manual",
                  event_date=datetime(2026, 12, 1, 20, 0),
                  quizmaster_id=setup["other_qm"].id)
    db_session.add(event)
    db_session.commit()
    login(client, setup["qm"])
    token, _ = token_for(client)

    response = scan_post(client, token, setup["other"], url=f"/quizmaster/events/{event.id}/scan",
                         venue="Elsewhere")

    assert response.status_code == 303
    assert fake_api.calls == []


def test_scan_needs_login_and_csrf(client, setup, fake_api):
    anonymous = scan_post(client, "x", setup["rover"])
    assert anonymous.status_code == 303 and "/auth/login" in anonymous.headers["location"]

    login(client, setup["qm"])
    token_for(client)
    forged = scan_post(client, "forged", setup["rover"])
    assert forged.status_code == 403
    assert fake_api.calls == []


def test_rejects_non_images_and_large_uploads(client, setup, fake_api, monkeypatch):
    login(client, setup["qm"])
    token, _ = token_for(client)

    text = scan_post(client, token, setup["rover"], photo=b"%PDF-1.4 not a photo", content_type="application/pdf")
    disguised = scan_post(client, token, setup["rover"], photo=b"GIF89a" + b"\0" * 100)
    monkeypatch.setattr(score_sheet_scan, "MAX_UPLOAD_BYTES", 1000)
    large = scan_post(client, token, setup["rover"], photo=photo_bytes())

    assert text.status_code == 400
    assert disguised.status_code == 400
    assert large.status_code == 413
    assert fake_api.calls == []


def test_api_failure_keeps_form_usable(client, db_session, setup, fake_api):
    import anthropic
    import httpx2

    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    fake_api.error = anthropic.APITimeoutError(request=request)
    login(client, setup["qm"])
    token, _ = token_for(client)

    response = scan_post(client, token, setup["rover"])

    assert response.status_code == 200
    assert 'id="scan-error"' in response.text
    assert "zu lange" in response.text
    assert 'id="results-form"' in response.text
    assert db_session.query(Event).count() == 0


def test_refusal_and_garbage_are_friendly_errors(client, setup, fake_api):
    login(client, setup["qm"])
    token, _ = token_for(client)
    fake_api.stop_reason = "refusal"
    refused = scan_post(client, token, setup["rover"])
    fake_api.stop_reason = "end_turn"
    fake_api.answer = "not json"
    garbage = scan_post(client, token, setup["rover"])
    fake_api.answer = {"rows": []}
    empty = scan_post(client, token, setup["rover"])

    for response in (refused, garbage, empty):
        assert response.status_code == 200
        assert 'id="scan-error"' in response.text


def test_rate_limit_per_user(client, setup, fake_api, monkeypatch):
    monkeypatch.setattr(score_sheet_scan, "scan_limiter", RateLimiter(max_requests=2, window_seconds=3600))
    fake_api.answer = {"rows": [row("Quizzly Bears", [1, 1, 1, 1, 1, 1], total=6)]}
    login(client, setup["qm"])
    token, _ = token_for(client)

    statuses = [scan_post(client, token, setup["rover"]).status_code for _ in range(3)]

    assert statuses == [200, 200, 429]
    assert len(fake_api.calls) == 2


def test_team_names_are_escaped(client, setup, fake_api):
    fake_api.answer = {"rows": [row('<script>alert(1)</script>"x', [1, 1, 1, 1, 1, 1])]}
    login(client, setup["qm"])
    token, _ = token_for(client)

    response = scan_post(client, token, setup["rover"])

    assert "<script>alert(1)" not in response.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;&#34;x" in response.text


# --------------------------------------------------------------------------- #
# Validation of the model's answer                                             #
# --------------------------------------------------------------------------- #

def test_build_rows_drops_implausible_values(db_session, setup):
    data = {"rows": [
        row("A", [5, -1, 500, "7,5", True, None], total=float("inf"), tiebreak=-3),
        {"team_name": 42, "scores": "nope"},
        "garbage",
    ]}
    result = score_sheet_scan.build_rows(db_session, setup["rover"].id, data, 6)

    first = result.rows[0]
    assert first["rounds"] == ["5", "", "", "7.5", "", ""]
    assert {"r2", "r3", "r5", "r6", "total", "tiebreak"} <= first["flags"]
    assert "r1" not in first["flags"] and "r4" not in first["flags"]
    assert first["points"] == ""  # incomplete rounds, total unreadable: nothing guessed
    assert first["tiebreak"] == ""


def test_build_rows_flags_extra_columns_and_odd_values(db_session, setup):
    data = {"rows": [row("Brainstormers", [1, 2, 3, 4, 5, 6, 7], total=28),
                     row("Quizzly Bears", [1.3, 2, 3, 4, 5, 6])]}
    result = score_sheet_scan.build_rows(db_session, setup["rover"].id, data, 6)

    assert {f"r{n}" for n in range(1, 7)} <= result.rows[0]["flags"]
    assert result.rows[1]["flags"] == {"r1"}  # 1.3 is no plausible (half) point value
    assert result.matched == 2


def test_build_rows_for_total_only_leagues(db_session, setup):
    data = {"rows": [row("Quizzly Bears", [], total=31), row("New Crew", [10, 11])]}
    result = score_sheet_scan.build_rows(db_session, setup["rover"].id, data, 0)

    assert result.rows[0]["points"] == "31" and result.rows[0]["flags"] == set()
    assert result.rows[1]["points"] == "21"
    assert {"total", "new", "name"} <= result.rows[1]["flags"]
    assert result.new_teams == ["New Crew"]


def test_build_rows_without_rows_is_an_error(db_session, setup):
    with pytest.raises(score_sheet_scan.ScanError) as exc:
        score_sheet_scan.build_rows(db_session, setup["rover"].id, {"rows": "x"}, 6)
    assert exc.value.code == "no_rows"


def test_prepare_image_downscales_png(monkeypatch):
    jpeg = score_sheet_scan.prepare_image(photo_bytes("PNG", size=(4000, 3000)), "image/png")
    image = Image.open(io.BytesIO(jpeg))
    assert image.format == "JPEG"
    assert max(image.size) == score_sheet_scan.MAX_EDGE


def test_prepare_image_rejects_pixel_bombs(monkeypatch):
    monkeypatch.setattr(score_sheet_scan, "MAX_SOURCE_PIXELS", 1000)
    with pytest.raises(score_sheet_scan.ScanError) as exc:
        score_sheet_scan.prepare_image(photo_bytes(size=(100, 100)), "image/jpeg")
    assert exc.value.code == "unreadable"


def test_scan_on_own_draft_night(client, db_session, setup, fake_api):
    event = Event(name="Quiz", league_id=setup["rover"].id, location="Irish Rover", source="manual",
                  event_date=datetime(2026, 12, 1, 20, 0), quizmaster_id=setup["qm"].id, status="draft")
    db_session.add(event)
    db_session.commit()
    fake_api.answer = {"rows": [row("Quizzly Bears", [1, 1, 1, 1, 1, 1], total=6)]}
    login(client, setup["qm"])
    token, page = token_for(client, f"/quizmaster/events/{event.id}/edit")
    assert f'action="/quizmaster/events/{event.id}/scan"' in page.text

    response = scan_post(client, token, setup["rover"], url=f"/quizmaster/events/{event.id}/scan")

    assert response.status_code == 200, response.text
    assert 'name="team_name" value="Quizzly Bears"' in response.text
    assert f'action="/quizmaster/events/{event.id}/edit"' in response.text
    db_session.refresh(event)
    assert event.status == "draft" and not event.results
