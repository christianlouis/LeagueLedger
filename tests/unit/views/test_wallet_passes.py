#!/usr/bin/env python3
"""Apple/Google Wallet team passes (#180)."""
import io
import json
import re
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import jwt
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs7
from cryptography.x509.oid import NameOID
from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient
from starlette.middleware.sessions import SessionMiddleware

from app import wallet, wallet_apple, wallet_google
from app.models import Event, League, Season, Team, TeamMembership, User, WalletDevice, WalletPass
from app.quiz_results import ResultRow, replace_results
from app.templates_config import templates
from app.views import wallet as wallet_views
from app.views.teams import routes as team_routes

APP_DIR = Path(__file__).resolve().parents[3] / "app"
PASS_TYPE = "pass.net.leagueledger.test"


def _cert(name, key, issuer=None, issuer_key=None):
    now = datetime.now(timezone.utc)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    return (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer or subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=30))
        .sign(issuer_key or key, hashes.SHA256())
    )


@pytest.fixture(scope="module")
def apple_keys():
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca = _cert("Test WWDR", ca_key)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    cert = _cert("Pass Type ID: " + PASS_TYPE, key, ca.subject, ca_key)
    pem = serialization.Encoding.PEM
    return {
        "cert": cert.public_bytes(pem).decode(),
        "key": key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode(),
        "wwdr": ca.public_bytes(pem).decode(),
    }


@pytest.fixture(scope="module")
def google_key():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()).decode()
    public = key.public_key().public_bytes(serialization.Encoding.PEM,
                                           serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    return private, public


@pytest.fixture()
def wallets_on(monkeypatch, apple_keys, google_key):
    monkeypatch.setenv("APPLE_WALLET_PASS_TYPE_ID", PASS_TYPE)
    monkeypatch.setenv("APPLE_WALLET_TEAM_ID", "975U2ZESBM")
    monkeypatch.setenv("APPLE_WALLET_CERT", apple_keys["cert"].replace("\n", "\\n"))  # literal \n like k8s envs
    monkeypatch.setenv("APPLE_WALLET_KEY", apple_keys["key"])
    monkeypatch.setenv("APPLE_WALLET_WWDR_CERT", apple_keys["wwdr"])
    monkeypatch.setenv("GOOGLE_WALLET_ISSUER_ID", "3388000000012345678")
    monkeypatch.setenv("GOOGLE_WALLET_SERVICE_ACCOUNT", json.dumps({
        "client_email": "wallet@leagueledger.iam.gserviceaccount.com",
        "private_key": google_key[0], "private_key_id": "kid1"}))


@pytest.fixture()
def wallet_client(session_factory, monkeypatch):
    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    monkeypatch.setitem(templates.env.globals, "is_quizmaster", lambda user_id: False)
    app = FastAPI()
    app.add_middleware(SessionMiddleware, secret_key="test-secret")
    app.mount("/static", StaticFiles(directory=str(APP_DIR / "static")), name="static")
    app.include_router(wallet_views.router, prefix="/wallet")
    app.include_router(wallet_views.apple_router, prefix="/wallet/apple")
    app.include_router(team_routes.router, prefix="/teams")
    for module in (wallet_views, team_routes):
        app.dependency_overrides[module.get_db] = override_get_db

    @app.get("/_test/login/{user_id}")
    async def _login(request: Request, user_id: int):
        request.session["user_id"] = user_id
        return {"ok": True}

    wallet_views.add_limiter.reset()
    wallet_views.service_limiter.reset()
    with TestClient(app) as client:
        yield client


@pytest.fixture()
def league(db_session):
    rover = League(name="Irish Rover", slug="irish-rover", is_active=True, publisher_name="Irish Rover Hamburg")
    db_session.add(rover)
    db_session.commit()
    year = date.today().year
    db_session.add(Season(league_id=rover.id, name=f"Rover League {year}", start_date=date(year, 1, 1),
                          end_date=date(year, 12, 31)))
    db_session.commit()
    return rover


def night(db, league, when, names, status="published"):
    event = Event(name="Pub Quiz", league_id=league.id, location="Irish Rover", source="manual",
                  event_date=when, status=status)
    db.add(event)
    db.flush()
    replace_results(db, event, league, [ResultRow(name, points) for name, points in names])
    db.commit()
    return event


@pytest.fixture()
def member(db_session, league):
    night(db_session, league, datetime(date.today().year, 1, 7, 19), [("Quizzly Bears", 40), ("Pub Fiction", 30)])
    bears = db_session.query(Team).filter_by(name="Quizzly Bears").one()
    anna = User(username="anna", email="anna@example.org", is_active=True, language="de")
    bob = User(username="bob", email="bob@example.org", is_active=True)
    db_session.add_all([anna, bob])
    db_session.commit()
    db_session.add(TeamMembership(user_id=anna.id, team_id=bears.id))
    db_session.commit()
    return anna, bob, bears


def csrf(client, team_id):
    page = client.get(f"/teams/{team_id}")
    match = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    assert match, "wallet form missing on the team page"
    return match.group(1)


def test_content_has_team_data_and_no_personal_data(db_session, league, member):
    anna, _, bears = member
    planned = Event(name="Pub Quiz", league_id=league.id, location="Irish Rover", status="planned",
                    event_date=datetime.now() + timedelta(days=5))
    db_session.add(planned)
    wallet_pass = WalletPass(serial=wallet.new_serial(), user_id=anna.id, team_id=bears.id)
    db_session.add(wallet_pass)
    db_session.commit()
    content = wallet.pass_content(db_session, wallet_pass)
    assert content["team"] == "Quizzly Bears" and content["league"] == "Irish Rover"
    assert content["place"] == "1/2" and content["points"] == "10"
    assert content["next_night"].startswith(planned.event_date.date().isoformat())
    assert content["labels"]["points"] == "Ligapunkte"  # Anna reads German
    assert content["team_url"].endswith(f"/teams/{bears.id}")
    dumped = json.dumps(content)
    assert "anna" not in dumped.lower()


def test_team_page_hides_wallet_without_config_or_membership(wallet_client, db_session, member):
    anna, bob, bears = member
    wallet_client.get(f"/_test/login/{anna.id}")
    assert "/wallet/teams/" not in wallet_client.get(f"/teams/{bears.id}").text  # not configured


def test_member_adds_apple_pass_and_downloads_signed_pkpass(wallet_client, db_session, member, wallets_on,
                                                           apple_keys):
    anna, bob, bears = member
    wallet_client.get(f"/_test/login/{bob.id}")
    assert "/wallet/teams/" not in wallet_client.get(f"/teams/{bears.id}").text  # bob is no member
    wallet_client.get(f"/_test/login/{anna.id}")
    token = csrf(wallet_client, bears.id)

    refused = wallet_client.post(f"/wallet/teams/{bears.id}/apple", data={"csrf_token": "nope"},
                                 follow_redirects=False)
    assert refused.headers["location"].endswith("?wallet=error#wallet")

    added = wallet_client.post(f"/wallet/teams/{bears.id}/apple", data={"csrf_token": token},
                               follow_redirects=False)
    assert added.status_code == 303 and ".pkpass?t=" in added.headers["location"]
    # The signed link also works without the session (the app hands it to Safari) ...
    assert TestClient(wallet_client.app).get(added.headers["location"]).status_code == 200
    # ... but not without the token.
    assert TestClient(wallet_client.app).get(added.headers["location"].split("?")[0]).status_code == 404
    download = wallet_client.get(added.headers["location"])
    assert download.status_code == 200
    assert download.headers["content-type"] == wallet_apple.CONTENT_TYPE

    archive = zipfile.ZipFile(io.BytesIO(download.content))
    names = set(archive.namelist())
    assert {"pass.json", "manifest.json", "signature", "icon.png", "icon@2x.png", "logo.png"} <= names
    manifest = json.loads(archive.read("manifest.json"))
    import hashlib
    for name, digest in manifest.items():
        assert hashlib.sha1(archive.read(name)).hexdigest() == digest
    data = json.loads(archive.read("pass.json"))
    assert data["passTypeIdentifier"] == PASS_TYPE and data["teamIdentifier"] == "975U2ZESBM"
    assert data["generic"]["primaryFields"][0]["value"] == "Quizzly Bears"
    assert data["barcodes"][0]["message"].endswith(f"/teams/{bears.id}")
    assert data["webServiceURL"].endswith("/wallet/apple")
    assert len(data["authenticationToken"]) >= 16
    certs = pkcs7.load_der_pkcs7_certificates(archive.read("signature"))
    subjects = {cert.subject.rfc4514_string() for cert in certs}
    assert "CN=Test WWDR" in subjects and any(PASS_TYPE in subject for subject in subjects)

    db_session.expire_all()
    stored = db_session.query(WalletPass).one()
    assert stored.apple and stored.content_hash  # baseline for the refresh loop

    wallet_client.get(f"/_test/login/{bob.id}")
    assert wallet_client.get(added.headers["location"].split("?")[0]).status_code == 404  # only the owner


def test_google_save_link_is_a_signed_jwt_with_the_object(wallet_client, db_session, member, wallets_on,
                                                          google_key):
    anna, _, bears = member
    wallet_client.get(f"/_test/login/{anna.id}")
    token = csrf(wallet_client, bears.id)
    response = wallet_client.post(f"/wallet/teams/{bears.id}/google", data={"csrf_token": token},
                                  follow_redirects=False)
    assert response.status_code == 303
    url = response.headers["location"]
    assert url.startswith(wallet_google.SAVE_URL)
    claims = jwt.decode(url[len(wallet_google.SAVE_URL):], google_key[1], algorithms=["RS256"], audience="google")
    obj = claims["payload"]["genericObjects"][0]
    assert obj["classId"] == "3388000000012345678.leagueledger_team"
    assert obj["header"]["defaultValue"]["value"] == "Quizzly Bears"
    assert obj["barcode"]["value"].endswith(f"/teams/{bears.id}")
    assert claims["origins"] == ["http://testserver"]


def test_passkit_web_service(wallet_client, db_session, member, wallets_on):
    anna, _, bears = member
    wallet_pass = WalletPass(serial=wallet.new_serial(), user_id=anna.id, team_id=bears.id, apple=True)
    db_session.add(wallet_pass)
    db_session.commit()
    base = f"/wallet/apple/v1/devices/dev123/registrations/{PASS_TYPE}/{wallet_pass.serial}"
    good = {"Authorization": f"ApplePass {wallet.auth_token(wallet_pass.serial)}"}

    assert wallet_client.post(base, json={"pushToken": "tok"},
                              headers={"Authorization": "ApplePass wrong"}).status_code == 401
    assert wallet_client.post(base.replace(PASS_TYPE, "pass.other"), json={"pushToken": "tok"},
                              headers=good).status_code == 401
    assert wallet_client.post(base, json={"pushToken": "tok"}, headers=good).status_code == 201
    assert wallet_client.post(base, json={"pushToken": "tok"}, headers=good).status_code == 200

    serials = wallet_client.get(f"/wallet/apple/v1/devices/dev123/registrations/{PASS_TYPE}")
    assert serials.json()["serialNumbers"] == [wallet_pass.serial]
    tag = serials.json()["lastUpdated"]
    assert wallet_client.get(f"/wallet/apple/v1/devices/dev123/registrations/{PASS_TYPE}",
                             params={"passesUpdatedSince": tag}).status_code == 204

    latest = wallet_client.get(f"/wallet/apple/v1/passes/{PASS_TYPE}/{wallet_pass.serial}", headers=good)
    assert latest.status_code == 200 and latest.headers["last-modified"]
    assert wallet_client.get(f"/wallet/apple/v1/passes/{PASS_TYPE}/{wallet_pass.serial}",
                             headers={**good, "If-Modified-Since": latest.headers["last-modified"]}).status_code == 304
    assert wallet_client.get(f"/wallet/apple/v1/passes/{PASS_TYPE}/{wallet_pass.serial}").status_code == 401

    assert wallet_client.delete(base, headers=good).status_code == 200
    assert db_session.query(WalletDevice).count() == 0
    assert wallet_client.post("/wallet/apple/v1/log", json={"logs": ["x"]}).status_code == 200


def test_refresh_pushes_only_on_change_and_voids_left_teams(db_session, league, member, wallets_on):
    anna, _, bears = member
    wallet_pass = WalletPass(serial=wallet.new_serial(), user_id=anna.id, team_id=bears.id, apple=True, google=True)
    db_session.add(wallet_pass)
    db_session.flush()
    db_session.add(WalletDevice(pass_id=wallet_pass.id, device_id="dev1", push_token="tok1"))
    db_session.commit()
    pushed, patched = [], []

    def push(tokens):
        pushed.append(list(tokens))
        return []

    def run():
        return wallet.refresh_passes(db_session, push=push, patch_google=lambda p, c: patched.append(c))

    run()  # first computation: baseline only, nothing sent
    assert pushed == [] and patched == []
    run()
    assert pushed == []

    night(db_session, league, datetime(date.today().year, 1, 21, 19), [("Pub Fiction", 50), ("Quizzly Bears", 20)])
    run()
    assert pushed == [["tok1"]] and patched[-1]["place"] == "2/2"

    db_session.query(TeamMembership).filter_by(user_id=anna.id).delete()
    db_session.commit()
    stats = run()
    assert stats["revoked"] == 1 and patched[-1]["voided"] is True and len(pushed) == 2

    db_session.query(WalletPass).update({"revoked_at": wallet.utcnow() - timedelta(days=8)})
    db_session.commit()
    assert run()["deleted"] == 1
    assert db_session.query(WalletPass).count() == 0 and db_session.query(WalletDevice).count() == 0


def test_dead_push_tokens_are_dropped(db_session, league, member, wallets_on):
    anna, _, bears = member
    wallet_pass = WalletPass(serial=wallet.new_serial(), user_id=anna.id, team_id=bears.id, apple=True,
                             content_hash="stale")
    db_session.add(wallet_pass)
    db_session.flush()
    db_session.add(WalletDevice(pass_id=wallet_pass.id, device_id="dev1", push_token="gone"))
    db_session.commit()
    wallet.refresh_passes(db_session, push=lambda tokens: ["gone"], patch_google=lambda p, c: None)
    assert db_session.query(WalletDevice).count() == 0


def test_remove_voids_and_readd_gets_a_new_serial(wallet_client, db_session, member, wallets_on):
    anna, _, bears = member
    wallet_client.get(f"/_test/login/{anna.id}")
    token = csrf(wallet_client, bears.id)
    wallet_client.post(f"/wallet/teams/{bears.id}/apple", data={"csrf_token": token}, follow_redirects=False)
    first = db_session.query(WalletPass).one().serial
    removed = wallet_client.post(f"/wallet/passes/{first}/remove", data={"csrf_token": token},
                                 follow_redirects=False)
    assert removed.headers["location"].endswith("?wallet=removed#wallet")
    db_session.expire_all()
    assert db_session.query(WalletPass).one().revoked_at is not None
    assert wallet_client.get(f"/wallet/passes/{first}.pkpass").status_code == 404
    wallet_client.post(f"/wallet/teams/{bears.id}/apple", data={"csrf_token": token}, follow_redirects=False)
    db_session.expire_all()
    again = db_session.query(WalletPass).one()
    assert again.serial != first and again.revoked_at is None


def test_account_deletion_voids_passes(db_session, member):
    anna, _, bears = member
    db_session.add(WalletPass(serial=wallet.new_serial(), user_id=anna.id, team_id=bears.id))
    db_session.commit()
    assert wallet.revoke_user(db_session, anna.id) == 1
    db_session.commit()
    assert wallet.user_passes(db_session, anna.id) == []


def test_google_patch_uses_service_account_token(db_session, member, wallets_on):
    anna, _, bears = member
    wallet_pass = WalletPass(serial=wallet.new_serial(), user_id=anna.id, team_id=bears.id)
    db_session.add(wallet_pass)
    db_session.commit()
    calls = []

    class FakeResponse:
        def __init__(self, status, body=None):
            self.status_code, self._body, self.text = status, body or {}, ""

        def json(self):
            return self._body

        def raise_for_status(self):
            pass

    class FakeClient:
        def post(self, url, data=None):
            calls.append(("token", url))
            return FakeResponse(200, {"access_token": "abc", "expires_in": 3600})

        def patch(self, url, json=None, headers=None):
            calls.append(("patch", url, headers["Authorization"], json["state"]))
            return FakeResponse(200)

    wallet_google._token_cache.clear()
    content = wallet.pass_content(db_session, wallet_pass)
    assert wallet_google.patch_object(wallet_pass, content, client=FakeClient()) is True
    assert calls[-1] == ("patch", f"{wallet_google.API}/genericObject/3388000000012345678.{wallet_pass.serial}",
                         "Bearer abc", "ACTIVE")
