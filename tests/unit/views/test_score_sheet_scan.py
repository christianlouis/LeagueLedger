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
from app.models import Event, EventResult, League, LeagueQuizmaster, Pub, Team, TeamAlias, User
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
    monkeypatch.setattr(score_sheet_scan, "decode_limiter", RateLimiter(max_requests=30, window_seconds=3600))
    monkeypatch.delenv("SCORE_SHEET_EFFORT", raising=False)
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
    assert call["output_config"]["effort"] == "low"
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


# --------------------------------------------------------------------------- #
# Hardening (review of #273)                                                   #
# --------------------------------------------------------------------------- #

def _multipart(token, league, photo):
    boundary = "scanboundary"
    parts = []
    for key, value in {"csrf_token": token, "league_id": str(league.id), "venue": "Irish Rover",
                       "name": "Pub Quiz", "event_date": date.today().isoformat()}.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode())
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="sheet_photo"; filename="s.jpg"\r\n'
                 "Content-Type: image/jpeg\r\n\r\n".encode() + photo + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def test_chunked_upload_without_content_length_is_refused(client, setup, fake_api, monkeypatch):
    parsed = []
    monkeypatch.setattr(score_sheet_scan, "prepare_image", lambda *a: parsed.append(a) or b"")
    login(client, setup["qm"])
    token, _ = token_for(client)
    body, content_type = _multipart(token, setup["rover"], photo_bytes())

    def chunks():  # a generator body makes httpx send Transfer-Encoding: chunked
        yield body

    response = client.post("/quizmaster/results/scan", content=chunks(),
                           headers={"content-type": content_type})

    assert response.status_code == 411
    assert 'id="scan-error"' in response.text
    assert 'id="results-form"' in response.text
    assert parsed == [] and fake_api.calls == []


def test_declared_size_over_the_cap_is_refused_before_parsing(client, setup, fake_api, monkeypatch):
    from app.views import quizmaster as qm_views

    monkeypatch.setattr(score_sheet_scan, "MAX_UPLOAD_BYTES", 1000)
    monkeypatch.setattr(qm_views, "SCAN_BODY_ALLOWANCE", 0)
    login(client, setup["qm"])
    token, _ = token_for(client)

    response = scan_post(client, token, setup["rover"])

    assert response.status_code == 413
    assert fake_api.calls == []


def test_declared_body_size_helper():
    from app.utils.uploads import declared_body_size

    assert declared_body_size({"content-length": "100"}, 100) is None
    assert declared_body_size({"content-length": "101"}, 100) == "too_large"
    assert declared_body_size({}, 100) == "length_required"
    assert declared_body_size({"content-length": "-1"}, 100) == "length_required"
    assert declared_body_size({"content-length": "abc"}, 100) == "length_required"
    assert declared_body_size({"content-length": "10", "transfer-encoding": "chunked"}, 100) == "length_required"


def test_decode_limit_is_checked_before_decoding(client, setup, fake_api, monkeypatch):
    decoded = []
    real = score_sheet_scan.prepare_image
    monkeypatch.setattr(score_sheet_scan, "prepare_image", lambda *a: decoded.append(1) or real(*a))
    monkeypatch.setattr(score_sheet_scan, "decode_limiter", RateLimiter(max_requests=1, window_seconds=3600))
    login(client, setup["qm"])
    token, _ = token_for(client)

    first = scan_post(client, token, setup["rover"], photo=b"not an image")
    second = scan_post(client, token, setup["rover"])

    assert first.status_code == 400
    assert second.status_code == 429
    assert len(decoded) == 1
    assert fake_api.calls == []


def test_full_decode_formats_have_a_lower_pixel_cap(monkeypatch):
    monkeypatch.setattr(score_sheet_scan, "MAX_FULL_DECODE_PIXELS", 5000)
    assert score_sheet_scan.prepare_image(photo_bytes(size=(100, 100)), "image/jpeg")
    for fmt, mime in (("PNG", "image/png"), ("WEBP", "image/webp")):
        with pytest.raises(score_sheet_scan.ScanError) as exc:
            score_sheet_scan.prepare_image(photo_bytes(fmt, size=(100, 100)), mime)
        assert exc.value.code == "unreadable"
    assert score_sheet_scan.MAX_FULL_DECODE_PIXELS < score_sheet_scan.MAX_SOURCE_PIXELS


def test_decoding_is_bounded_by_a_semaphore(monkeypatch):
    import threading

    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(score_sheet_scan, "DECODE_SLOTS", slots)
    monkeypatch.setattr(score_sheet_scan, "DECODE_WAIT_SECONDS", 0.01)
    slots.acquire()
    try:
        with pytest.raises(score_sheet_scan.ScanError) as exc:
            score_sheet_scan.prepare_image(photo_bytes(), "image/jpeg")
        assert exc.value.code == "timeout"
    finally:
        slots.release()
    assert score_sheet_scan.prepare_image(photo_bytes(), "image/jpeg")  # slot released again


def test_client_fits_proxy_timeouts(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    api = score_sheet_scan._client()
    assert api.max_retries == 0
    assert float(api.timeout) <= 55


@pytest.mark.parametrize("value,expected", [(None, "low"), ("medium", "medium"), ("HIGH", "high"),
                                            ("bogus", "low")])
def test_effort_is_configurable(monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv("SCORE_SHEET_EFFORT", raising=False)
    else:
        monkeypatch.setenv("SCORE_SHEET_EFFORT", value)
    assert score_sheet_scan.scan_effort() == expected


def test_effort_accepted_by_installed_sdk():
    from typing import get_args, get_type_hints

    from anthropic.types.output_config_param import OutputConfigParam

    hints = get_type_hints(OutputConfigParam)
    literal = next(arg for arg in get_args(hints["effort"]) if get_args(arg))
    assert set(get_args(literal)) == score_sheet_scan.EFFORTS


def test_schema_uses_any_of_instead_of_type_arrays():
    def walk(node):
        if isinstance(node, dict):
            assert not isinstance(node.get("type"), list), node
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(score_sheet_scan.RESPONSE_SCHEMA)
    total = score_sheet_scan.RESPONSE_SCHEMA["properties"]["rows"]["items"]["properties"]["total"]
    assert total == {"anyOf": [{"type": "number"}, {"type": "null"}]}


def test_scan_of_night_in_frozen_league_is_blocked(client, db_session, setup, fake_api):
    pub = Pub(name="Irish Rover", slug="irish-rover-pub", plan="subscription", plan_status="frozen")
    db_session.add(pub)
    db_session.flush()
    rover = db_session.get(League, setup["rover"].id)
    event = Event(name="Quiz", league_id=rover.id, location="Irish Rover", source="manual",
                  event_date=datetime(2026, 12, 1, 20, 0), quizmaster_id=setup["qm"].id, status="draft")
    db_session.add(event)
    db_session.commit()
    login(client, setup["qm"])
    token, _ = token_for(client, f"/quizmaster/events/{event.id}/edit")
    rover.pub_id = pub.id
    db_session.commit()

    response = scan_post(client, token, setup["rover"], url=f"/quizmaster/events/{event.id}/scan")

    assert response.status_code == 403
    assert 'id="scan-error"' in response.text
    assert fake_api.calls == []


def test_build_rows_queries_the_league_once(db_session, setup):
    from sqlalchemy import event as sa_event

    statements = []
    engine = db_session.get_bind()
    listener = lambda *args: statements.append(args[2])  # noqa: E731
    data = {"rows": [row(f"Team {n}", [1, 1, 1, 1, 1, 1]) for n in range(30)]
            + [row("die quizbären", [1, 1, 1, 1, 1, 1]), row("brainstormers", [1, 1, 1, 1, 1, 1])]}
    league_id = setup["rover"].id
    sa_event.listen(engine, "before_cursor_execute", listener)
    try:
        result = score_sheet_scan.build_rows(db_session, league_id, data, 6)
    finally:
        sa_event.remove(engine, "before_cursor_execute", listener)

    assert len(statements) <= 2, statements
    assert [r["team_name"] for r in result.rows[-2:]] == ["Quizzly Bears", "Brainstormers"]
    assert result.matched == 2


def test_add_row_script_focuses_the_team_name(client, setup, fake_api):
    login(client, setup["qm"])
    _, page = token_for(client)
    assert "clone.querySelector('input[name=\"team_name\"]')" in page.text
    assert "clone.querySelector('input').focus()" not in page.text
    assert re.search(r'<script nonce="[^"]+">\s*document.getElementById\(\'add-row\'\)', page.text)


def test_privacy_note_names_anthropic(client, setup, fake_api):
    login(client, setup["qm"])
    _, page = token_for(client)
    assert "Anthropic (Claude-API)" in page.text
    assert "nicht gespeichert" in page.text
