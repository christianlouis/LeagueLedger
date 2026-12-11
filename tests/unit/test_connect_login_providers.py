"""Connecting Google/Apple/... to a signed-in account from the profile page.

Admin accounts are never linked by e-mail (see app.auth.linking), so the owner
signs in with the existing method once and connects the new provider here.
"""
import re

import pytest
from test_security_endpoints import ORIGIN, client, data, db_factory, login  # noqa: F401  (fixtures)

from app.auth import linking
from app.auth.linking import OAuthLinkError, link_identity, resolve_oauth_user, unlink_identity
from app.models import User
from app.views import auth as auth_view


def info(subject, email="boss@example.com", verified=True):
    return {"id": subject, "email": email, "email_verified": verified, "name": "Boss"}


@pytest.fixture()
def db(db_factory, monkeypatch):
    monkeypatch.delenv("OAUTH_TRUSTED_EMAIL_PROVIDERS", raising=False)
    session = db_factory()
    yield session
    session.close()


@pytest.fixture()
def fake_provider(monkeypatch):
    """Google as an available provider; the test sets what it returns."""
    state = {"user_info": info("g-admin"), "session_state": None}
    manager = auth_view.oauth_manager

    monkeypatch.setattr(manager, "get_available_providers", lambda: [
        {"id": "google", "name": "Google", "icon": "fab fa-google", "color": "#fff"},
        {"id": "apple", "name": "Apple", "icon": "fab fa-apple", "color": "#000"},
    ])

    async def get_login_url(request, provider_id, redirect_uri):
        state["session_state"] = request.session.get("session_id")
        return f"https://idp.example/{provider_id}/authorize"

    async def get_user_info(request, provider_id, redirect_uri, code):
        return state["user_info"]

    monkeypatch.setattr(manager, "get_login_url", get_login_url)
    monkeypatch.setattr(manager, "get_user_info", get_user_info)
    return state


def connect(client, provider="google", token=None):
    if token is None:
        page = client.get("/auth/profile").text
        match = re.search(r'/auth/connect/[a-z]+\?token=([^"&]+)', page)
        token = match.group(1) if match else ""
    return client.get(f"/auth/connect/{provider}?token={token}")


def callback(client, state, provider="google"):
    return client.get(f"/auth/oauth-callback/{provider}?code=abc&state={state}")


# --- linking rules ---------------------------------------------------------------------

def test_admin_connects_google_and_then_signs_in_with_it(db, data):
    admin = db.get(User, data["admin"])
    admin.oauth_provider, admin.oauth_id = "authentik", "ak-1"
    db.commit()
    with pytest.raises(OAuthLinkError):  # still never by e-mail alone
        resolve_oauth_user(db, "google", info("g-admin"))
    assert link_identity(db, admin, "google", info("g-admin")) is True
    assert admin.oauth_provider == "authentik" and admin.additional_oauth_providers == {"google": "g-admin"}
    result = resolve_oauth_user(db, "google", info("g-admin", verified=False))
    assert result.user.id == data["admin"] and not result.linked and not result.created
    assert linking.connected_providers(admin) == {"authentik": "primary", "google": "additional"}


def test_apple_relay_address_signs_in_after_connecting(db, data):
    player = db.get(User, data["player"])
    relay = "abc123@privaterelay.appleid.com"
    link_identity(db, player, "apple", info("apple-1", email=relay))
    assert player.email == "player@example.com"  # account e-mail unchanged
    result = resolve_oauth_user(db, "apple", info("apple-1", email=relay))
    assert result.user.id == data["player"] and not result.created


def test_password_account_gets_connected_login_as_primary(db, data):
    player = db.get(User, data["player"])
    link_identity(db, player, "google", info("g-p", email="player@example.com"))
    assert player.oauth_provider == "google" and player.oauth_id == "g-p"
    assert player.hashed_password  # password keeps working


def test_identity_of_another_account_cannot_be_connected(db, data):
    player = db.get(User, data["player"])
    admin = db.get(User, data["admin"])
    link_identity(db, player, "google", info("g-shared"))
    with pytest.raises(OAuthLinkError):
        link_identity(db, admin, "google", info("g-shared"))
    assert not admin.additional_oauth_providers and admin.oauth_provider is None


def test_reconnecting_same_identity_is_a_no_op_and_second_account_is_refused(db, data):
    admin = db.get(User, data["admin"])
    admin.oauth_provider, admin.oauth_id = "authentik", "ak-1"
    db.commit()
    assert link_identity(db, admin, "google", info("g-1")) is True
    assert link_identity(db, admin, "google", info("g-1")) is False
    with pytest.raises(OAuthLinkError):
        link_identity(db, admin, "google", info("g-2"))
    with pytest.raises(OAuthLinkError):
        link_identity(db, admin, "google", info(""))


def test_reserved_admin_provider_binds_on_connect(db, data):
    admin = db.get(User, data["admin"])
    admin.oauth_provider, admin.oauth_id = "authentik", None  # ADMIN_OAUTH_PROVIDER reservation
    db.commit()
    link_identity(db, admin, "google", info("g-1"))
    assert admin.oauth_provider == "authentik" and admin.oauth_id is None
    assert admin.additional_oauth_providers == {"google": "g-1"}


def test_only_additional_logins_can_be_disconnected(db, data):
    admin = db.get(User, data["admin"])
    admin.oauth_provider, admin.oauth_id = "authentik", "ak-1"
    db.commit()
    link_identity(db, admin, "google", info("g-1"))
    assert unlink_identity(db, admin, "authentik") is False
    assert unlink_identity(db, admin, "google") is True
    assert admin.additional_oauth_providers is None and admin.oauth_id == "ak-1"
    with pytest.raises(OAuthLinkError):  # back to the e-mail rule
        resolve_oauth_user(db, "google", info("g-1"))


# --- HTTP flow -------------------------------------------------------------------------

def test_connect_flow_binds_google_to_signed_in_admin(client, data, db_factory, fake_provider):
    login(client, data["admin"])
    started = connect(client)
    assert started.status_code == 303
    assert started.headers["location"] == "https://idp.example/google/authorize"
    done = callback(client, fake_provider["session_state"])
    assert done.status_code == 303
    assert done.headers["location"].startswith("/auth/profile?message=Login+connected")
    db = db_factory()
    assert linking.connected_providers(db.get(User, data["admin"])) == {"google": "primary"}
    db.close()
    # still signed in as the admin
    profile = client.get("/auth/profile")
    assert profile.status_code == 200 and "connected-logins" in profile.text


def test_connect_requires_login_token_and_known_provider(client, data, fake_provider):
    assert connect(client, token="x").headers["location"] == "/auth/login"
    login(client, data["admin"])
    resp = connect(client, provider="myspace")
    assert "error=" in resp.headers["location"]
    forged = connect(client, token="forged")  # e.g. a link on another site
    assert "expired" in forged.headers["location"]


def test_connect_is_a_link_not_a_form(client, data, fake_provider):
    """CSP form-action 'self' blocks a form whose response redirects to the IdP."""
    login(client, data["admin"])
    page = client.get("/auth/profile").text
    assert 'action="/auth/connect/' not in page and 'href="/auth/connect/google?token=' in page
    assert "form-action 'self'" in client.get("/auth/profile").headers["content-security-policy"]


def test_connect_with_wrong_state_or_expired_intent_binds_nothing(client, data, db_factory, fake_provider, monkeypatch):
    login(client, data["admin"])
    connect(client)
    bad = callback(client, "forged-state")
    assert bad.headers["location"].startswith("/auth/login?error=")
    connect(client)
    monkeypatch.setattr(auth_view, "OAUTH_CONNECT_TTL_SECONDS", -1)
    expired = callback(client, fake_provider["session_state"])
    assert "expired" in expired.headers["location"]
    db = db_factory()
    assert linking.connected_providers(db.get(User, data["admin"])) == {}
    db.close()


def test_plain_login_ignores_abandoned_connect(client, data, db_factory, fake_provider):
    login(client, data["admin"])
    connect(client)  # abandoned at the provider
    client.get("/auth/oauth-login/google")  # plain login drops the connect intent
    fake_provider["user_info"] = info("g-player", email="player@example.com")
    resp = callback(client, fake_provider["session_state"])
    assert resp.headers["location"] == "/dashboard"
    db = db_factory()
    assert linking.connected_providers(db.get(User, data["admin"])) == {}
    assert db.get(User, data["player"]).oauth_id == "g-player"
    db.close()


def test_profile_lists_providers_and_disconnect_works(client, data, db_factory, fake_provider):
    db = db_factory()
    admin = db.get(User, data["admin"])
    admin.additional_oauth_providers = {"google": "g-1"}
    db.commit()
    db.close()
    login(client, data["admin"])
    page = client.get("/auth/profile").text
    assert "/auth/disconnect/google" in page and "/auth/connect/apple" in page
    resp = client.post("/auth/disconnect/google", headers={"Origin": ORIGIN})
    assert "message=Login+disconnected" in resp.headers["location"]
    db = db_factory()
    assert db.get(User, data["admin"]).additional_oauth_providers is None
    db.close()


def test_admin_refusal_points_to_profile(db, data):
    with pytest.raises(OAuthLinkError, match="Connected logins"):
        resolve_oauth_user(db, "google", info("g-x"))
