"""Sign in with Apple: client-secret JWT, ID-token checks, the sealed
cross-site form_post and the full login flow against an in-memory DB."""
import json
import time
from urllib.parse import parse_qs, urlsplit

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.auth.apple as apple
import app.auth.middleware as auth_middleware
import app.db as app_db
from app import main
from app.auth.oauth import oauth_manager
from app.models import Base, User

CLIENT_ID = "net.leagueledger.signin"
TEAM_ID = "TEAM123456"
KEY_ID = "KEY1234567"


def _pem(private_key):
    return private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


@pytest.fixture(scope="module")
def apple_key():
    return ec.generate_private_key(ec.SECP256R1())


@pytest.fixture(scope="module")
def id_token_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture()
def provider(monkeypatch, apple_key, id_token_key):
    monkeypatch.setenv("APPLE_CLIENT_ID", CLIENT_ID)
    monkeypatch.setenv("APPLE_TEAM_ID", TEAM_ID)
    monkeypatch.setenv("APPLE_KEY_ID", KEY_ID)
    # As it arrives from a k8s secret pasted on one line.
    monkeypatch.setenv("APPLE_PRIVATE_KEY", _pem(apple_key).replace("\n", "\\n"))
    p = apple.AppleOAuth()

    class _Jwks:
        def get_signing_key_from_jwt(self, token):
            return type("K", (), {"key": id_token_key.public_key()})()

    p._jwks_client = _Jwks()
    monkeypatch.setitem(oauth_manager.providers, "apple", p)
    return p


def _id_token(key, nonce, **overrides):
    now = int(time.time())
    claims = {
        "iss": apple.APPLE_ISSUER, "aud": CLIENT_ID, "sub": "001234.apple-subject",
        "iat": now, "exp": now + 600, "nonce": nonce,
        "email": "abc123@privaterelay.appleid.com", "email_verified": "true",
        "is_private_email": "true",
    }
    claims.update(overrides)
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": "apple-kid"})


def test_button_hidden_without_full_configuration(monkeypatch):
    for name in ("APPLE_CLIENT_ID", "APPLE_TEAM_ID", "APPLE_KEY_ID", "APPLE_PRIVATE_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("APPLE_CLIENT_ID", CLIENT_ID)
    assert apple.AppleOAuth().client is None


def test_broken_private_key_disables_button(monkeypatch):
    monkeypatch.setenv("APPLE_CLIENT_ID", CLIENT_ID)
    monkeypatch.setenv("APPLE_TEAM_ID", TEAM_ID)
    monkeypatch.setenv("APPLE_KEY_ID", KEY_ID)
    monkeypatch.setenv("APPLE_PRIVATE_KEY", "not a key")
    assert apple.AppleOAuth().client is None


def test_client_secret_is_short_lived_es256_jwt(provider, apple_key):
    token = provider.client_secret(now=1_000_000)
    assert jwt.get_unverified_header(token) == {"alg": "ES256", "kid": KEY_ID, "typ": "JWT"}
    claims = jwt.decode(
        token, apple_key.public_key(), algorithms=["ES256"],
        audience="https://appleid.apple.com", options={"verify_exp": False},
    )
    assert claims["iss"] == TEAM_ID and claims["sub"] == CLIENT_ID
    assert claims["exp"] - claims["iat"] <= 300


def test_id_token_checks(provider, id_token_key):
    good = provider.verify_id_token(_id_token(id_token_key, "n1"), "n1")
    assert good["sub"] == "001234.apple-subject"
    for bad_token, nonce in (
        (_id_token(id_token_key, "n1"), "other-nonce"),
        (_id_token(id_token_key, "n1", aud="someone.else"), "n1"),
        (_id_token(id_token_key, "n1", iss="https://evil.example"), "n1"),
        (_id_token(id_token_key, "n1", exp=int(time.time()) - 3600), "n1"),
        (_id_token(rsa.generate_private_key(public_exponent=65537, key_size=2048), "n1"), "n1"),
    ):
        with pytest.raises(HTTPException):
            provider.verify_id_token(bad_token, nonce)


def test_normalized_data_uses_first_login_name_and_verified_flag(provider):
    data = provider.get_normalized_user_data({
        "sub": "s1", "email": "a@privaterelay.appleid.com", "email_verified": "true",
        "_apple_name": {"firstName": "Ada", "lastName": "Lovelace"},
    })
    assert data["id"] == "s1" and data["email_verified"] is True
    assert (data["first_name"], data["last_name"], data["name"]) == ("Ada", "Lovelace", "Ada Lovelace")
    assert "_apple_name" not in data["raw"]
    repeat = provider.get_normalized_user_data({"sub": "s1", "email": "a@x.de"})
    assert repeat["name"] is None and repeat["email_verified"] is True
    managed = provider.get_normalized_user_data({"sub": "s2", "email": "b@x.de", "email_verified": "false"})
    assert managed["email_verified"] is False


def test_sealed_callback_is_encrypted_tamper_proof_and_expires(monkeypatch):
    sealed = apple.seal_callback("k" * 40, {
        "code": "secret-code", "state": "st", "user": json.dumps({"name": {"firstName": "Ada"}, "email": "x"}),
    })
    # Fernet output is random base64: check long markers only ("Ada" can occur by chance).
    assert "secret-code" not in sealed and "firstName" not in sealed
    opened = apple.open_callback("k" * 40, sealed)
    assert opened["code"] == "secret-code" and opened["user"] == {"name": {"firstName": "Ada"}}
    assert apple.open_callback("other-key" * 5, sealed) is None
    assert apple.open_callback("k" * 40, sealed[:-4] + "AAAA") is None
    real_time = time.time
    monkeypatch.setattr(time, "time", lambda: real_time() + apple.CALLBACK_TOKEN_TTL_SECONDS + 60)
    assert apple.open_callback("k" * 40, sealed) is None


def test_malformed_user_field_is_ignored():
    sealed = apple.seal_callback("k" * 40, {"code": "c", "state": "s", "user": "{not json"})
    assert apple.open_callback("k" * 40, sealed)["user"] == {}


# --- full flow -------------------------------------------------------------

@pytest.fixture()
def db_factory(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    for module in (app_db, auth_middleware):
        monkeypatch.setattr(module, "SessionLocal", factory)

    def override_get_db():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    main.app.dependency_overrides[app_db.get_db] = override_get_db
    yield factory
    main.app.dependency_overrides.clear()
    engine.dispose()


class _FakeResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


def _patch_token_endpoint(monkeypatch, id_token_key, captured, status=200):
    async def fake_post(self, url, data=None, headers=None):
        captured.update(url=url, data=data)
        if status != 200:
            return _FakeResponse(status, {"error": "invalid_grant"})
        return _FakeResponse(200, {"id_token": _id_token(id_token_key, captured["nonce"])})

    monkeypatch.setattr(apple.httpx.AsyncClient, "post", fake_post)


def _start_login(client):
    response = client.get("/auth/oauth-login/apple")
    assert response.status_code in (302, 307)
    url = urlsplit(response.headers["location"])
    assert f"{url.scheme}://{url.netloc}{url.path}" == apple.APPLE_AUTHORIZE_URL
    params = {k: v[0] for k, v in parse_qs(url.query).items()}
    assert params["response_mode"] == "form_post" and params["scope"] == "name email"
    assert params["redirect_uri"] == "http://testserver/auth/oauth-callback/apple"
    return params


def test_full_apple_login_creates_verified_account(provider, db_factory, id_token_key, monkeypatch):
    client = TestClient(main.app, follow_redirects=False)
    params = _start_login(client)
    captured = {"nonce": params["nonce"]}
    _patch_token_endpoint(monkeypatch, id_token_key, captured)

    # Apple's cross-site POST; the test client sends the session cookie, the
    # browser would not. Either way the CSRF origin check must let it through.
    posted = client.post(
        "/auth/oauth-callback/apple",
        data={"code": "auth-code", "state": params["state"],
              "user": json.dumps({"name": {"firstName": "Ada", "lastName": "Lovelace"}})},
        headers={"Origin": "https://appleid.apple.com"},
    )
    assert posted.status_code == 303
    assert "auth-code" not in posted.headers["location"]
    assert "set-cookie" not in posted.headers  # the POST must not replace the session

    done = client.get(posted.headers["location"])
    assert done.status_code == 303 and done.headers["location"] == "/dashboard"
    assert captured["url"] == apple.APPLE_TOKEN_URL
    assert captured["data"]["code"] == "auth-code"
    assert captured["data"]["redirect_uri"] == "http://testserver/auth/oauth-callback/apple"

    db = db_factory()
    user = db.query(User).filter(User.oauth_provider == "apple").one()
    assert user.oauth_id == "001234.apple-subject"
    assert user.email == "abc123@privaterelay.appleid.com" and user.is_verified
    assert (user.first_name, user.last_name) == ("Ada", "Lovelace")
    db.close()

    # Replaying the sealed callback fails: state was consumed with the old session.
    replay = client.get(posted.headers["location"])
    assert "error=" in replay.headers["location"]


def test_apple_callback_with_wrong_state_is_refused(provider, db_factory, id_token_key, monkeypatch):
    client = TestClient(main.app, follow_redirects=False)
    params = _start_login(client)
    captured = {"nonce": params["nonce"]}
    _patch_token_endpoint(monkeypatch, id_token_key, captured)
    posted = client.post("/auth/oauth-callback/apple", data={"code": "c", "state": "forged"})
    done = client.get(posted.headers["location"])
    assert "invalid+state" in done.headers["location"]
    assert "url" not in captured  # no code exchange happened


def test_apple_get_callback_without_sealed_payload_is_refused(provider, db_factory):
    client = TestClient(main.app, follow_redirects=False)
    response = client.get("/auth/oauth-callback/apple?code=x&state=y")
    assert response.status_code == 303 and "Apple+login+expired" in response.headers["location"]


def test_user_cancel_is_reported(provider, db_factory):
    client = TestClient(main.app, follow_redirects=False)
    params = _start_login(client)
    posted = client.post("/auth/oauth-callback/apple", data={"error": "user_cancelled_authorize", "state": params["state"]})
    done = client.get(posted.headers["location"])
    assert "user_cancelled_authorize" in done.headers["location"]


def test_failed_code_exchange_shows_generic_error(provider, db_factory, id_token_key, monkeypatch):
    client = TestClient(main.app, follow_redirects=False)
    params = _start_login(client)
    _patch_token_endpoint(monkeypatch, id_token_key, {"nonce": params["nonce"]}, status=400)
    posted = client.post("/auth/oauth-callback/apple", data={"code": "c", "state": params["state"]})
    done = client.get(posted.headers["location"])
    assert done.headers["location"].startswith("/auth/login?error=")


def test_apple_email_verified_rules():
    from app.auth.apple import apple_email_verified

    assert apple_email_verified({"email": "a@example.com", "email_verified": True})
    assert apple_email_verified({"email": "a@example.com", "email_verified": "true"})
    # Apple does not always include the claim; it only shares verified addresses.
    assert apple_email_verified({"email": "a@example.com"})
    assert not apple_email_verified({"email": "a@example.com", "email_verified": "false"})
    assert not apple_email_verified({"email": "a@example.com", "email_verified": False})
    assert not apple_email_verified({"email_verified": True})


def test_static_url_has_content_hash():
    from starlette.testclient import TestClient

    from app.main import app

    html = TestClient(app).get("/auth/login").text
    assert "/static/css/styles.css?v=" in html
