"""Second batch of security fixes: OAuth account linking, admin redirects,
template globals, uploads, mail escaping, login rate limit, multi-use QR codes."""
import io
from pathlib import Path

import pytest
from PIL import Image
from test_security_endpoints import ORIGIN, client, data, db_factory, login  # noqa: F401  (fixtures)

from app import main, redemptions
from app.auth import linking
from app.auth.linking import OAuthLinkError, resolve_oauth_user
from app.models import QRCode, QRRedemption, Team, TeamMembership, User
from app.security import get_password_hash
from app.utils import mail, uploads
from app.views import auth as auth_view

REPO = Path(__file__).resolve().parents[2]


# --- 1. OAuth account linking ------------------------------------------------------------

def oauth_info(email, verified, subject="sub-1", **extra):
    info = {"id": subject, "email": email, "email_verified": verified, "name": "Someone"}
    info.update(extra)
    return info


@pytest.fixture()
def db(db_factory, monkeypatch):
    monkeypatch.delenv("OAUTH_TRUSTED_EMAIL_PROVIDERS", raising=False)
    session = db_factory()
    yield session
    session.close()


def test_unverified_provider_email_cannot_take_over_existing_account(db, data):
    with pytest.raises(OAuthLinkError):
        resolve_oauth_user(db, "microsoft", oauth_info("player@example.com", verified=False))
    player = db.get(User, data["player"])
    assert player.oauth_provider is None and not player.additional_oauth_providers


def test_verified_provider_email_links_existing_account(db, data):
    result = resolve_oauth_user(db, "google", oauth_info("player@example.com", verified=True, subject="g-42"))
    assert result.linked and result.user.id == data["player"]
    assert result.user.oauth_provider == "google" and result.user.oauth_id == "g-42"
    # second login is matched by identity
    again = resolve_oauth_user(db, "google", oauth_info("player@example.com", verified=False, subject="g-42"))
    assert again.user.id == data["player"] and not again.linked


def test_admin_account_is_never_linked_by_email(db, data):
    with pytest.raises(OAuthLinkError):
        resolve_oauth_user(db, "google", oauth_info("boss@example.com", verified=True))
    admin = db.get(User, data["admin"])
    assert admin.oauth_provider is None


def test_admin_can_rebind_own_provider_with_verified_email(db, data):
    admin = db.get(User, data["admin"])
    admin.oauth_provider, admin.oauth_id = "authentik", ""  # legacy row without stored subject
    db.commit()
    with pytest.raises(OAuthLinkError):
        resolve_oauth_user(db, "authentik", oauth_info("boss@example.com", verified=False, subject="ak-1"))
    result = resolve_oauth_user(db, "authentik", oauth_info("boss@example.com", verified=True, subject="ak-1"))
    assert result.user.id == data["admin"] and result.user.oauth_id == "ak-1"


def test_admin_oauth_provider_lets_operator_admin_sign_in_via_own_idp(db, data, monkeypatch):
    from app import db_init

    monkeypatch.setenv("ADMIN_EMAIL", "boss@example.com")
    monkeypatch.setenv("ADMIN_OAUTH_PROVIDER", "Authentik")
    monkeypatch.setenv("OAUTH_TRUSTED_EMAIL_PROVIDERS", "authentik")
    # Without the reservation the admin is refused (rule 3) ...
    with pytest.raises(OAuthLinkError):
        resolve_oauth_user(db, "authentik", oauth_info("boss@example.com", verified=False, subject="ak-9"))
    marked = db_init.prepare_admin_oauth(db)
    assert marked is not None and marked.oauth_provider == "authentik" and not marked.oauth_id
    # ... other providers still cannot take the account over ...
    with pytest.raises(OAuthLinkError):
        resolve_oauth_user(db, "google", oauth_info("boss@example.com", verified=True, subject="g-1"))
    # ... the operator's IdP binds its subject on the first login, then matches by identity.
    result = resolve_oauth_user(db, "authentik", oauth_info("boss@example.com", verified=False, subject="ak-9"))
    assert result.user.id == data["admin"] and result.user.oauth_id == "ak-9"
    assert result.user.hashed_password  # password login keeps working
    with pytest.raises(OAuthLinkError):
        resolve_oauth_user(db, "authentik", oauth_info("boss@example.com", verified=True, subject="ak-other"))
    # Once bound, a restart leaves the account alone.
    assert db_init.prepare_admin_oauth(db) is None


def test_admin_oauth_provider_needs_admin_email_and_skips_bound_accounts(db, data, monkeypatch):
    from app import db_init

    monkeypatch.setenv("ADMIN_OAUTH_PROVIDER", "authentik")
    monkeypatch.delenv("ADMIN_EMAIL", raising=False)
    assert db_init.prepare_admin_oauth(db) is None
    monkeypatch.setenv("ADMIN_EMAIL", "player@example.com")  # not an admin
    assert db_init.prepare_admin_oauth(db) is None
    admin = db.get(User, data["admin"])
    admin.oauth_provider, admin.oauth_id = "google", "g-7"
    db.commit()
    monkeypatch.setenv("ADMIN_EMAIL", "boss@example.com")
    assert db_init.prepare_admin_oauth(db) is None
    assert db.get(User, data["admin"]).oauth_provider == "google"


def test_trusted_provider_setting_counts_as_verified(db, data, monkeypatch):
    monkeypatch.setenv("OAUTH_TRUSTED_EMAIL_PROVIDERS", "authentik")
    result = resolve_oauth_user(db, "authentik", oauth_info("player@example.com", verified=False, subject="ak-7"))
    assert result.linked and result.user.id == data["player"]
    assert not linking.email_is_verified("facebook", {"email_verified": False})


def test_linking_to_unverified_squatter_account_revokes_its_credentials(db):
    squatter = User(username="squat", email="victim@example.com", hashed_password=get_password_hash("attacker-pass-1"),
                    is_verified=False, is_active=True)
    db.add(squatter)
    db.commit()
    result = resolve_oauth_user(db, "google", oauth_info("victim@example.com", verified=True, subject="g-v"))
    assert result.user.id == squatter.id
    assert result.user.hashed_password is None and result.user.is_verified


def test_new_account_records_provider_verification(db):
    result = resolve_oauth_user(db, "facebook", oauth_info("new@example.com", verified=False, subject="fb-1"))
    assert result.created and result.user.is_verified is False and result.user.is_admin is not True


def test_provider_normalisation_reports_verification():
    from app.auth.oauth import oauth_manager
    assert oauth_manager.get_provider("microsoft").get_normalized_user_data({"mail": "a@b.c"})["email_verified"] is False
    assert oauth_manager.get_provider("google").get_normalized_user_data({"email_verified": "true"})["email_verified"] is True
    assert oauth_manager.get_provider("discord").get_normalized_user_data({"verified": True})["email_verified"] is True
    assert oauth_manager.get_provider("github").get_normalized_user_data({"email": "x@y.z"})["email_verified"] is False
    assert oauth_manager.get_provider("authentik").get_normalized_user_data({"sub": "abc"})["id"] == "abc"


def test_oauth_callback_rejects_missing_or_wrong_state(client, data, monkeypatch):
    async def fake_user_info(*args, **kwargs):  # pragma: no cover - must not be reached
        raise AssertionError("provider must not be called without valid state")
    monkeypatch.setattr(auth_view.oauth_manager, "get_user_info", fake_user_info)
    resp = client.get("/auth/oauth-callback/google?code=abc&state=forged")
    assert resp.status_code == 303 and "invalid+state" in resp.headers["location"]


def test_oauth_callback_refuses_admin_takeover_end_to_end(client, data, monkeypatch):
    async def fake_user_info(*args, **kwargs):
        return oauth_info("boss@example.com", verified=True, subject="evil")
    monkeypatch.setattr(auth_view.oauth_manager, "get_user_info", fake_user_info)
    # put a known state into the session
    import base64
    import json

    from itsdangerous import TimestampSigner
    cookie = TimestampSigner(main.SECRET_KEY).sign(base64.b64encode(json.dumps({"session_id": "st-1"}).encode())).decode()
    client.cookies.set("session", cookie)
    resp = client.get("/auth/oauth-callback/google?code=abc&state=st-1")
    assert resp.status_code == 303
    assert resp.headers["location"].startswith("/auth/login?error=")
    assert "administrator" in resp.headers["location"]


# --- 2. require_admin / 3. template globals ---------------------------------------------

def test_admin_pages_redirect_anonymous_and_forbid_non_admins(client, data):
    resp = client.get("/admin/models")
    assert resp.status_code == 303 and resp.headers["location"] == "/auth/login?next=/admin/models"
    login(client, data["player"])
    assert client.get("/admin/models").status_code == 403
    assert client.get("/admin/team").status_code == 403
    login(client, data["admin"])
    assert client.get("/admin/models").status_code == 200


def test_template_globals_see_the_logged_in_user(client, data):
    from fastapi import Request

    @main.app.get("/__test__/state-user")
    async def state_user(request: Request):
        return {"user": getattr(request.state.user, "username", None)}

    try:
        login(client, data["player"])
        seen = client.get("/__test__/state-user").json()
    finally:
        main.app.router.routes = [r for r in main.app.router.routes if getattr(r, "path", "") != "/__test__/state-user"]
    assert seen == {"user": "player"}


# --- 4. uploads, mail, Docker -----------------------------------------------------------

def make_image(fmt="PNG", size=(800, 600), mode="RGB", exif=False):
    img = Image.new(mode, size, (200, 30, 30) if mode == "RGB" else (200, 30, 30, 128))
    buf = io.BytesIO()
    kwargs = {}
    if exif:
        ex = Image.Exif()
        ex[0x010F] = "SecretCam"  # Make
        kwargs["exif"] = ex.tobytes()
    img.save(buf, format=fmt, **kwargs)
    return buf.getvalue()


@pytest.fixture()
def upload_dir(tmp_path, monkeypatch):
    target = tmp_path / "profile_pictures"
    monkeypatch.setattr(uploads, "PROFILE_PICTURE_DIR", target)
    return target


def test_profile_picture_is_reencoded_and_resized(client, data, upload_dir, db_factory):
    login(client, data["player"])
    resp = client.post("/auth/update-profile-picture", headers={"Origin": ORIGIN},
                       files={"file": ("me.jpg", make_image("JPEG", exif=True), "image/jpeg")})
    assert resp.status_code == 303
    stored = list(upload_dir.iterdir())
    assert len(stored) == 1
    with Image.open(stored[0]) as img:
        assert max(img.size) <= 512
        assert not img.getexif()  # metadata stripped
    db = db_factory()
    assert db.get(User, data["player"]).picture.endswith(stored[0].name)
    db.close()


@pytest.mark.parametrize("payload,name", [
    (b"<?php system($_GET['c']); ?>", "shell.png"),
    (b"GIF89a" + b"\x00" * 100, "anim.png"),
    (b"", "empty.jpg"),
])
def test_non_image_uploads_are_rejected(client, data, upload_dir, payload, name):
    login(client, data["player"])
    resp = client.post("/auth/update-profile-picture", headers={"Origin": ORIGIN},
                       files={"file": (name, payload, "image/png")})
    assert resp.status_code == 400
    assert not upload_dir.exists() or not any(upload_dir.iterdir())


def test_oversized_upload_is_rejected(monkeypatch):
    with pytest.raises(uploads.UploadRejected):
        uploads.read_limited(io.BytesIO(b"x" * 2000), limit=1000)
    with pytest.raises(uploads.UploadRejected):
        uploads.sanitize_image(make_image("GIF"))


def test_polyglot_payload_is_dropped_by_reencoding():
    data = make_image("PNG", size=(10, 10)) + b"<script>alert(1)</script>"
    assert b"<script>" not in uploads.sanitize_image(data)


def test_picture_delete_never_leaves_upload_dir(tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("keep")
    target = tmp_path / "pics"
    target.mkdir()
    assert not uploads.delete_profile_picture_file("/static/uploads/profile_pictures/../secret.txt", target)
    assert not uploads.delete_profile_picture_file("https://example.com/a.png", target)
    assert secret.exists()


def test_mail_templates_escape_user_input():
    html = mail.env.get_template("email/team_join_request.html").render(
        captain_name="Cap", requester_name='<a href="https://evil">x</a>', team_name="<b>T</b>",
        message="<script>alert(1)</script>", approve_url="u", deny_url="d",
    )
    assert "<script>" not in html and '<a href="https://evil">' not in html
    assert "&lt;script&gt;" in html
    assert mail.safe_header("Join\r\nBcc: victim@example.com") == "Join Bcc: victim@example.com"


def test_dockerfile_is_production_safe():
    dockerfile = (REPO / "Dockerfile").read_text()
    cmd_lines = [line for line in dockerfile.splitlines() if line.startswith("CMD")]
    assert cmd_lines and "--reload" not in cmd_lines[0]
    users = [line.split()[1] for line in dockerfile.splitlines() if line.startswith("USER ")]
    assert users and users[-1] not in ("root", "0")
    dockerignore = (REPO / ".dockerignore").read_text().splitlines()
    assert ".env" in dockerignore and ".git" in dockerignore


# --- 5. login rate limit ------------------------------------------------------------------

def test_login_is_rate_limited_per_account(client, data):
    statuses = [
        client.post("/auth/login", data={"username": "player", "password": "wrong"}, headers={"Origin": ORIGIN}).status_code
        for _ in range(auth_view.login_account_limiter.max_requests + 1)
    ]
    assert 429 not in statuses[:-1] and statuses[-1] == 429
    # even the right password is refused while limited
    resp = client.post("/auth/login", data={"username": "player", "password": "player-password-1"}, headers={"Origin": ORIGIN})
    assert resp.status_code == 429
    # other accounts are unaffected
    ok = client.post("/auth/login", data={"username": "boss", "password": "correct horse battery"}, headers={"Origin": ORIGIN})
    assert ok.status_code == 303


def test_login_errors_do_not_reveal_whether_account_exists(client, data):
    unknown = client.post("/auth/login", data={"username": "nobody", "password": "x"}, headers={"Origin": ORIGIN}).text
    wrong = client.post("/auth/login", data={"username": "player", "password": "x"}, headers={"Origin": ORIGIN}).text
    assert "Invalid username/email or password" in unknown and "Invalid username/email or password" in wrong


# --- 6. multi-use QR codes ----------------------------------------------------------------

@pytest.fixture()
def multi(data, db_factory):
    """A max_uses=2 code plus three teams with one member each (player is in team 1)."""
    db = db_factory()
    code = QRCode(code="multi-use-code-abcdefghijklmnopqrstuvwxyz", points=5, max_uses=2, league_id=data["league"])
    db.add(code)
    ids = {"code": code.code, "teams": [data["team"]], "users": [data["player"]]}
    for i in (2, 3):
        user = User(username=f"p{i}", email=f"p{i}@example.com", is_verified=True, is_active=True)
        team = Team(name=f"Team {i}", league_id=data["league"])
        db.add_all([user, team])
        db.commit()
        db.add(TeamMembership(user_id=user.id, team_id=team.id))
        ids["teams"].append(team.id)
        ids["users"].append(user.id)
    db.commit()
    db.close()
    return ids


def apply(client, code, team_id):
    return client.post(f"/redeem/apply/{code}", data={"team_id": str(team_id)}, headers={"Origin": ORIGIN})


def test_multi_use_code_stops_at_max_uses_and_is_once_per_team(client, multi, db_factory):
    login(client, multi["users"][0])
    assert apply(client, multi["code"], multi["teams"][0]).status_code == 200
    assert apply(client, multi["code"], multi["teams"][0]).status_code == 409  # same team / user again
    login(client, multi["users"][1])
    assert apply(client, multi["code"], multi["teams"][1]).status_code == 200

    db = db_factory()
    rows = db.query(QRRedemption).order_by(QRRedemption.id).all()
    assert [(r.user_id, r.team_id, r.points, r.code) for r in rows] == [
        (multi["users"][0], multi["teams"][0], 5, multi["code"]),
        (multi["users"][1], multi["teams"][1], 5, multi["code"]),
    ]
    qr = db.query(QRCode).filter_by(code=multi["code"]).one()
    assert qr.use_count == 2 and qr.used
    db.close()


def test_third_team_is_refused_once_code_is_used_up(client, multi):
    for user_id, team_id in list(zip(multi["users"], multi["teams"], strict=True))[:2]:
        login(client, user_id)
        assert apply(client, multi["code"], team_id).status_code == 200
    login(client, multi["users"][2])
    resp = apply(client, multi["code"], multi["teams"][2])
    assert resp.status_code == 409 and "aufgebraucht" in resp.text  # German by default (#216)


def test_user_cannot_redeem_same_code_for_second_team(client, multi, db_factory):
    db = db_factory()
    db.add(TeamMembership(user_id=multi["users"][0], team_id=multi["teams"][1]))
    db.commit()
    db.close()
    login(client, multi["users"][0])
    assert apply(client, multi["code"], multi["teams"][0]).status_code == 200
    assert apply(client, multi["code"], multi["teams"][1]).status_code == 409


def test_leaderboard_counts_every_redemption_of_a_multi_use_code(client, multi):
    for user_id, team_id in list(zip(multi["users"], multi["teams"], strict=True))[:2]:
        login(client, user_id)
        apply(client, multi["code"], team_id)
    page = client.get("/leaderboard/").text
    assert page.count("Quizzards") >= 1 and "Team 2" in page
    import app.db as app_db
    from app.views.teams.utils import get_team_total_points
    db = app_db.SessionLocal()
    assert get_team_total_points(db, multi["teams"][0]) == 5
    assert get_team_total_points(db, multi["teams"][1]) == 5
    assert get_team_total_points(db, multi["teams"][2]) == 0
    db.close()


def test_backfill_creates_audit_rows_for_legacy_redemptions(data, db_factory):
    db = db_factory()
    legacy = QRCode(code="legacy-code", points=7, used=True, redeemed_by=data["player"],
                    redeemed_at_team=data["team"], league_id=data["league"])
    db.add(legacy)
    db.commit()
    assert redemptions.backfill_redemptions(db) == 1
    assert redemptions.backfill_redemptions(db) == 0  # idempotent
    row = db.query(QRRedemption).one()
    assert (row.team_id, row.points, row.source) == (data["team"], 7, "backfill")
    assert redemptions.team_points(db, data["team"]) == 7
    db.close()


def test_chunked_profile_picture_upload_is_refused_before_parsing(client, data, upload_dir):
    login(client, data["player"])
    boundary = "picboundary"
    body = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="me.jpg"\r\n'
            "Content-Type: image/jpeg\r\n\r\n").encode() + make_image("JPEG") + f"\r\n--{boundary}--\r\n".encode()

    def chunks():  # generator body -> Transfer-Encoding: chunked, no Content-Length
        yield body

    resp = client.post("/auth/update-profile-picture", content=chunks(),
                       headers={"Origin": ORIGIN, "content-type": f"multipart/form-data; boundary={boundary}"})
    assert resp.status_code == 411
    assert not upload_dir.exists() or not any(upload_dir.iterdir())
