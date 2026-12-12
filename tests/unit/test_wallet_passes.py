#!/usr/bin/env python3
"""Wallet passes (#180): opt-in, privacy of the pass, .pkpass signature,
PassKit web service, Google Wallet JWT, and everything off without credentials."""
import base64
import hashlib
import io
import json
import logging
import re
import zipfile
from datetime import date, datetime, timedelta, timezone

import httpx
import jwt
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.serialization import pkcs7
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient
from itsdangerous import TimestampSigner
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.auth.middleware as auth_middleware
import app.db as app_db
from app import main
from app.models import Base, Event, League, Team, TeamMembership, User, WalletPass, WalletPassRegistration
from app.player_privacy import export_user_data, set_points_visibility
from app.quiz_results import ResultRow, replace_results
from app.templates_config import templates
from app.views.teams import routes as team_routes
from app.wallet import apple as apple_wallet
from app.wallet import config as wallet_config
from app.wallet import google as google_wallet
from app.wallet import service

ORIGIN = "http://testserver"
PASS_TYPE_ID = "pass.net.leagueledger.test"
ISSUER_ID = "3388000000012345678"
SA_EMAIL = "wallet@leagueledger-test.iam.gserviceaccount.com"
WALLET_ENV = (*wallet_config.APPLE_ENV, "APPLE_PASS_KEY_PASSWORD", *wallet_config.GOOGLE_ENV)


# --------------------------------------------------------------------------- #
# Keys and certificates made in the test (never real credentials)
# --------------------------------------------------------------------------- #

def _key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _cert(subject_cn, key, issuer_cn=None, issuer_key=None, ca=False):
    now = datetime.now(timezone.utc)
    builder = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, subject_cn)]))
        .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, issuer_cn or subject_cn)]))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
    )
    return builder.sign(issuer_key or key, hashes.SHA256())


def _pem(cert):
    return cert.public_bytes(serialization.Encoding.PEM).decode()


@pytest.fixture(scope="module")
def pki():
    wwdr_key = _key()
    wwdr = _cert("Test WWDR G4", wwdr_key, ca=True)
    pass_key = _key()
    pass_cert = _cert(f"Pass Type ID: {PASS_TYPE_ID}", pass_key, "Test WWDR G4", wwdr_key)
    google_key = _key()
    return {"wwdr": wwdr, "pass_key": pass_key, "pass_cert": pass_cert, "google_key": google_key}


@pytest.fixture(autouse=True)
def no_wallet_env(monkeypatch):
    for name in WALLET_ENV:
        monkeypatch.delenv(name, raising=False)
    # Pushes and Google PATCHes never leave the test process.
    monkeypatch.setattr(service, "notify_in_background", lambda ids: None)


@pytest.fixture()
def apple_env(monkeypatch, pki):
    key_pem = pki["pass_key"].private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.BestAvailableEncryption(b"geheim"),
    ).decode()
    monkeypatch.setenv("APPLE_PASS_TYPE_ID", PASS_TYPE_ID)
    monkeypatch.setenv("APPLE_TEAM_ID", "ABCDE12345")
    # One-line env value with literal \n, as Kubernetes secrets often carry it
    monkeypatch.setenv("APPLE_PASS_CERT_PEM", _pem(pki["pass_cert"]).replace("\n", "\\n"))
    monkeypatch.setenv("APPLE_PASS_KEY_PEM", key_pem)
    monkeypatch.setenv("APPLE_PASS_KEY_PASSWORD", "geheim")
    # base64 works as well
    monkeypatch.setenv("APPLE_WWDR_CERT_PEM", base64.b64encode(_pem(pki["wwdr"]).encode()).decode())
    assert wallet_config.apple_enabled()
    return wallet_config.apple_config()


@pytest.fixture()
def google_env(monkeypatch, pki):
    account = {
        "type": "service_account",
        "client_email": SA_EMAIL,
        "private_key": pki["google_key"].private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ).decode(),
    }
    monkeypatch.setenv("GOOGLE_WALLET_ISSUER_ID", ISSUER_ID)
    monkeypatch.setenv("GOOGLE_WALLET_SERVICE_ACCOUNT_JSON", json.dumps(account))
    assert wallet_config.google_enabled()
    return wallet_config.google_config()


# --------------------------------------------------------------------------- #
# App, database and a quiz night
# --------------------------------------------------------------------------- #

@pytest.fixture()
def factory(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    for module in (app_db, auth_middleware):
        monkeypatch.setattr(module, "SessionLocal", session_factory)
    monkeypatch.setitem(templates.env.globals, "is_quizmaster", lambda user_id: False)

    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    for dep in (app_db.get_db, team_routes.get_db):
        main.app.dependency_overrides[dep] = override_get_db
    yield session_factory
    main.app.dependency_overrides.clear()
    engine.dispose()


@pytest.fixture()
def client(factory):
    return TestClient(main.app, follow_redirects=False, headers={"Origin": ORIGIN})


def login(client, user_id):
    payload = base64.b64encode(json.dumps({"user_id": user_id}).encode())
    client.cookies.set("session", TimestampSigner(main.SECRET_KEY).sign(payload).decode())


def book_night(db, league, results, day):
    event = Event(league_id=league.id, name="Quiz", location="Irish Rover",
                  event_date=datetime.combine(day, datetime.min.time()), source="manual")
    db.add(event)
    db.flush()
    replace_results(db, event, league, [ResultRow(name, points, players=players) for name, points, players in results])
    db.commit()
    return event


@pytest.fixture()
def quiz(factory):
    db = factory()
    league = League(name="Rover League", slug="rover", is_active=True)
    anna = User(username="anna_login", email="anna-secret@example.com", chosen_display_name="Anna Q",
                first_name="Anna", last_name="Schmidt", is_active=True, is_verified=True)
    bob = User(username="bob", email="bob-secret@example.com", is_active=True)
    db.add_all([league, anna, bob])
    db.commit()
    book_night(db, league, [("Quizzly Bears", 50, ["anna_login"]), ("Nerds", 40, ["bob"])],
               date.today() - timedelta(days=1))
    bears = db.query(Team).filter_by(name="Quizzly Bears").one()
    nerds = db.query(Team).filter_by(name="Nerds").one()
    db.add(TeamMembership(user_id=anna.id, team_id=bears.id, is_captain=True))
    db.add(TeamMembership(user_id=bob.id, team_id=nerds.id))
    db.commit()
    ids = {"league": league.id, "anna": anna.id, "bob": bob.id, "bears": bears.id, "nerds": nerds.id}
    db.close()
    return ids


def make_pass(factory, user_id, team_id, kind):
    db = factory()
    wallet_pass = service.get_or_create_pass(db, db.get(User, user_id), db.get(Team, team_id), kind)
    db.commit()
    data = {"id": wallet_pass.id, "serial": wallet_pass.serial, "token": wallet_pass.auth_token}
    db.close()
    return data


def unzip(body):
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def assert_private(text, *secrets):
    for secret in secrets:
        assert secret not in text, secret


# --------------------------------------------------------------------------- #
# Off and hidden without credentials
# --------------------------------------------------------------------------- #

def test_everything_is_off_and_hidden_without_credentials(client, factory, quiz):
    assert not wallet_config.wallet_enabled()
    login(client, quiz["anna"])
    assert client.get("/wallet").status_code == 404
    assert client.post("/wallet/passes", data={"kind": "player", "team_id": quiz["bears"],
                                               "consent": "1"}).status_code == 404
    assert client.get("/w/" + "a" * 32).status_code == 404
    assert client.get(f"/wallet/apple/v1/devices/dev/registrations/{PASS_TYPE_ID}").status_code == 404
    assert client.post("/wallet/apple/v1/log", json={"logs": []}).status_code == 404
    assert client.get("/wallet/logo.png").status_code == 404
    profile = client.get("/auth/profile")
    assert profile.status_code == 200
    assert 'id="wallet"' not in profile.text and 'href="/wallet' not in profile.text
    team_page = client.get(f"/teams/{quiz['bears']}")
    assert team_page.status_code == 200 and 'href="/wallet' not in team_page.text


def test_a_partial_or_broken_configuration_stays_off_and_never_logs_the_value(monkeypatch, caplog):
    monkeypatch.setenv("APPLE_PASS_TYPE_ID", PASS_TYPE_ID)
    assert not wallet_config.apple_enabled()  # the rest is missing
    for name in wallet_config.APPLE_ENV[1:]:
        monkeypatch.setenv(name, "not-a-pem-SECRETVALUE")
    with caplog.at_level(logging.WARNING):
        assert not wallet_config.apple_enabled()
    assert "APPLE_PASS_CERT_PEM" in caplog.text and "SECRETVALUE" not in caplog.text
    monkeypatch.setenv("GOOGLE_WALLET_ISSUER_ID", ISSUER_ID)
    monkeypatch.setenv("GOOGLE_WALLET_SERVICE_ACCOUNT_JSON", '{"private_key": "SECRETVALUE"}')
    with caplog.at_level(logging.WARNING):
        assert not wallet_config.google_enabled()
    assert "SECRETVALUE" not in caplog.text
    assert not wallet_config.wallet_enabled()


# --------------------------------------------------------------------------- #
# Opt-in UX
# --------------------------------------------------------------------------- #

def test_profile_and_team_page_offer_the_wallet_once_configured(client, quiz, apple_env):
    login(client, quiz["anna"])
    assert 'href="/wallet"' in client.get("/auth/profile").text
    assert f'href="/wallet?team_id={quiz["bears"]}' in client.get(f"/teams/{quiz['bears']}").text
    # not on a team the user is not in
    assert 'href="/wallet' not in client.get(f"/teams/{quiz['nerds']}").text
    page = client.get("/wallet")
    assert page.status_code == 200
    assert "Quizzly Bears" in page.text and "Nerds" not in page.text
    assert 'name="consent"' in page.text and "required" in page.text


def test_wallet_page_needs_login(client, quiz, apple_env):
    response = client.get("/wallet")
    assert response.status_code == 303 and response.headers["location"].startswith("/auth/login")


def test_creating_a_pass_needs_consent_and_membership(client, factory, quiz, apple_env):
    login(client, quiz["anna"])
    no_consent = client.post("/wallet/passes", data={"kind": "player", "team_id": quiz["bears"]})
    assert no_consent.status_code == 303 and "error=consent" in no_consent.headers["location"]
    foreign = client.post("/wallet/passes", data={"kind": "team", "team_id": quiz["nerds"], "consent": "1"})
    assert foreign.status_code == 403
    assert client.post("/wallet/passes", data={"kind": "admin", "team_id": quiz["bears"],
                                               "consent": "1"}).status_code == 400
    db = factory()
    assert db.query(WalletPass).count() == 0
    db.close()

    created = client.post("/wallet/passes", data={"kind": "player", "team_id": quiz["bears"], "consent": "1"})
    assert created.status_code == 303
    again = client.post("/wallet/passes", data={"kind": "player", "team_id": quiz["bears"], "consent": "1"})
    assert again.status_code == 303
    db = factory()
    passes = db.query(WalletPass).all()
    assert len(passes) == 1  # the same pass, not a second one
    serial = passes[0].serial
    db.close()
    assert len(serial) == 32 and int(serial, 16) >= 0
    page = client.get("/wallet").text
    assert f"/wallet/passes/{serial}/apple" in page
    assert f"/wallet/passes/{serial}/google" not in page  # Google Wallet not configured


def test_cross_site_post_is_blocked(client, quiz, apple_env):
    login(client, quiz["anna"])
    response = client.post("/wallet/passes", data={"kind": "player", "team_id": quiz["bears"], "consent": "1"},
                           headers={"Origin": "https://evil.example"})
    assert response.status_code == 403


# --------------------------------------------------------------------------- #
# The pass: privacy, manifest, signature
# --------------------------------------------------------------------------- #

def test_pass_json_contains_no_private_data(client, factory, quiz, apple_env):
    created = make_pass(factory, quiz["anna"], quiz["bears"], "player")
    login(client, quiz["anna"])
    response = client.get(f"/wallet/passes/{created['serial']}/apple")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/vnd.apple.pkpass"
    files = unzip(response.content)
    pass_json = json.loads(files["pass.json"])
    raw = files["pass.json"].decode()

    assert_private(raw, "anna-secret@example.com", "anna_login", "Schmidt")
    assert not re.search(r"[\w.+-]+@[\w-]+\.\w+", raw)  # no e-mail address at all
    assert pass_json["serialNumber"] == created["serial"]
    assert pass_json["passTypeIdentifier"] == PASS_TYPE_ID
    assert pass_json["teamIdentifier"] == "ABCDE12345"
    assert pass_json["webServiceURL"] == "http://testserver/wallet/apple"
    assert pass_json["authenticationToken"] == created["token"] and len(created["token"]) >= 16
    qr = pass_json["barcodes"][0]
    assert qr["format"] == "PKBarcodeFormatQR"
    assert qr["message"] == f"http://testserver/w/{created['serial']}"
    assert str(quiz["anna"]) not in qr["message"].rsplit("/", 1)[0]
    generic = pass_json["generic"]
    assert generic["primaryFields"][0]["value"] == "Anna Q"
    values = {field["key"]: field["value"] for section in generic.values() for field in section}
    assert values["team"] == "Quizzly Bears"
    assert values["points"] == "10" and values["place"].startswith("1 /")  # Anna's own league points
    assert pass_json["backgroundColor"] == "rgb(18, 60, 48)"


def test_hidden_player_gets_team_numbers_and_qr_goes_to_team_page(client, factory, quiz, apple_env):
    db = factory()
    anna = db.get(User, quiz["anna"])
    set_points_visibility(anna, False)
    db.commit()
    db.close()
    created = make_pass(factory, quiz["anna"], quiz["bears"], "player")
    db = factory()
    content = service.pass_content(db, db.get(WalletPass, created["id"]))
    db.close()
    keys = {item.key for item in content.auxiliary}
    assert keys == {"team_points", "team_place"}
    landing = client.get(f"/w/{created['serial']}")
    assert landing.status_code == 303 and landing.headers["location"] == f"/teams/{quiz['bears']}"


def test_public_landing_of_a_listed_player(client, factory, quiz, apple_env):
    created = make_pass(factory, quiz["anna"], quiz["bears"], "player")
    page = client.get(f"/w/{created['serial']}")
    assert page.status_code == 200
    assert "Anna Q" in page.text and "Quizzly Bears" in page.text
    assert_private(page.text, "anna-secret@example.com", "anna_login", "Schmidt")
    assert page.headers["referrer-policy"] == "no-referrer"
    assert page.headers["x-robots-tag"] == "noindex"
    team = make_pass(factory, quiz["anna"], quiz["bears"], "team")
    assert client.get(f"/w/{team['serial']}").headers["location"] == f"/teams/{quiz['bears']}"
    assert client.get("/w/" + "0" * 32).status_code == 404


def test_manifest_lists_the_sha1_of_every_file(client, factory, quiz, apple_env):
    created = make_pass(factory, quiz["anna"], quiz["bears"], "team")
    login(client, quiz["anna"])
    files = unzip(client.get(f"/wallet/passes/{created['serial']}/apple").content)
    manifest = json.loads(files["manifest.json"])
    assert {"pass.json", "icon.png", "icon@2x.png", "logo.png", "logo@2x.png"} <= set(manifest)
    assert set(manifest) == set(files) - {"manifest.json", "signature"}
    for name, digest in manifest.items():
        assert hashlib.sha1(files[name]).hexdigest() == digest  # noqa: S324


def _der(data, start=0):
    """(tag, content start, content end) of the DER element at ``start``."""
    tag, length = data[start], data[start + 1]
    position = start + 2
    if length & 0x80:
        count = length & 0x7F
        length = int.from_bytes(data[position:position + count], "big")
        position += count
    return tag, position, position + length


def _children(data, start, end):
    position = start
    while position < end:
        tag, content, stop = _der(data, position)
        yield tag, position, content, stop
        position = stop


MESSAGE_DIGEST_OID = bytes.fromhex("06092a864886f70d010904")


def test_signature_is_a_detached_pkcs7_by_the_pass_certificate(client, factory, quiz, apple_env, pki):
    created = make_pass(factory, quiz["anna"], quiz["bears"], "player")
    login(client, quiz["anna"])
    files = unzip(client.get(f"/wallet/passes/{created['serial']}/apple").content)
    signature, manifest = files["signature"], files["manifest.json"]

    certs = pkcs7.load_der_pkcs7_certificates(signature)
    assert {c.subject for c in certs} == {pki["pass_cert"].subject, pki["wwdr"].subject}

    # ContentInfo -> [0] -> SignedData
    _, content, end = _der(signature)
    parts = list(_children(signature, content, end))
    _, _, explicit, explicit_end = parts[1]
    _, signed_data, signed_end = _der(signature, explicit)
    fields = list(_children(signature, signed_data, signed_end))
    encap = fields[2]
    assert len(list(_children(signature, encap[2], encap[3]))) == 1  # detached: no eContent
    signer_infos = fields[-1]
    _, _, info_start, info_end = next(_children(signature, signer_infos[2], signer_infos[3]))
    info = list(_children(signature, info_start, info_end))
    attrs = next(item for item in info if item[0] == 0xA0)
    sig = next(item for item in info if item[0] == 0x04)
    signed_attrs = b"\x31" + signature[attrs[1] + 1:attrs[3]]  # [0] IMPLICIT -> SET for the signature
    pki["pass_cert"].public_key().verify(signature[sig[2]:sig[3]], signed_attrs, padding.PKCS1v15(),
                                         hashes.SHA256())
    at = signature.index(MESSAGE_DIGEST_OID, attrs[2], attrs[3]) + len(MESSAGE_DIGEST_OID)
    _, set_start, _ = _der(signature, at)
    _, digest_start, digest_end = _der(signature, set_start)
    assert signature[digest_start:digest_end] == hashlib.sha256(manifest).digest()


# --------------------------------------------------------------------------- #
# PassKit web service
# --------------------------------------------------------------------------- #

def _auth(token):
    return {"Authorization": f"ApplePass {token}"}


def test_web_service_registration_needs_the_pass_token(client, factory, quiz, apple_env):
    created = make_pass(factory, quiz["anna"], quiz["bears"], "player")
    url = f"/wallet/apple/v1/devices/device1/registrations/{PASS_TYPE_ID}/{created['serial']}"
    body = {"pushToken": "a" * 64}
    assert client.post(url, json=body).status_code == 401
    assert client.post(url, json=body, headers=_auth("wrong" * 8)).status_code == 401
    assert client.post(url, json=body, headers={"Authorization": f"Bearer {created['token']}"}).status_code == 401
    other_type = url.replace(PASS_TYPE_ID, "pass.other")
    assert client.post(other_type, json=body, headers=_auth(created["token"])).status_code == 401
    assert client.post(url, json={}, headers=_auth(created["token"])).status_code == 400
    assert client.post(url, json=body, headers=_auth(created["token"])).status_code == 201
    assert client.post(url, json=body, headers=_auth(created["token"])).status_code == 200
    db = factory()
    assert db.query(WalletPassRegistration).count() == 1
    db.close()


def test_web_service_serials_latest_pass_and_unregister(client, factory, quiz, apple_env):
    created = make_pass(factory, quiz["anna"], quiz["bears"], "player")
    token, serial = created["token"], created["serial"]
    client.post(f"/wallet/apple/v1/devices/device1/registrations/{PASS_TYPE_ID}/{serial}",
                json={"pushToken": "t" * 64}, headers=_auth(token))
    serials_url = f"/wallet/apple/v1/devices/device1/registrations/{PASS_TYPE_ID}"
    listing = client.get(serials_url)
    assert listing.status_code == 200
    assert listing.json()["serialNumbers"] == [serial]
    tag = listing.json()["lastUpdated"]
    assert client.get(serials_url, params={"passesUpdatedSince": tag}).status_code == 204
    assert client.get("/wallet/apple/v1/devices/unknown/registrations/" + PASS_TYPE_ID).status_code == 204

    latest_url = f"/wallet/apple/v1/passes/{PASS_TYPE_ID}/{serial}"
    assert client.get(latest_url).status_code == 401
    latest = client.get(latest_url, headers=_auth(token))
    assert latest.status_code == 200 and "pass.json" in unzip(latest.content)
    not_modified = client.get(latest_url, headers={**_auth(token), "If-Modified-Since": latest.headers["last-modified"]})
    assert not_modified.status_code == 304

    # A new quiz night changes Anna's points: the device sees the serial again.
    db = factory()
    league = db.get(League, quiz["league"])
    book_night(db, league, [("Quizzly Bears", 60, ["anna_login"]), ("Nerds", 30, ["bob"])], date.today())
    db.close()
    changed = client.get(serials_url, params={"passesUpdatedSince": tag})
    assert changed.status_code == 200 and changed.json()["serialNumbers"] == [serial]
    assert int(changed.json()["lastUpdated"]) > int(tag)
    values = {f["key"]: f["value"] for section in json.loads(unzip(
        client.get(latest_url, headers=_auth(token)).content)["pass.json"])["generic"].values() for f in section}
    assert values["points"] == "20"

    assert client.delete(f"/wallet/apple/v1/devices/device1/registrations/{PASS_TYPE_ID}/{serial}",
                         headers=_auth(token)).status_code == 200
    assert client.get(serials_url).status_code == 204
    assert client.post("/wallet/apple/v1/log", json={"logs": ["hello"]}).status_code == 200


def test_revoking_invalidates_the_serial(client, factory, quiz, apple_env):
    created = make_pass(factory, quiz["anna"], quiz["bears"], "player")
    login(client, quiz["anna"])
    assert client.get(f"/w/{created['serial']}").status_code == 200
    response = client.post(f"/wallet/passes/{created['serial']}/revoke")
    assert response.status_code == 303
    assert client.get(f"/w/{created['serial']}").status_code == 404
    assert client.get(f"/wallet/passes/{created['serial']}/apple").status_code == 404
    # The device still authenticates and gets a voided pass without QR code
    latest = client.get(f"/wallet/apple/v1/passes/{PASS_TYPE_ID}/{created['serial']}",
                        headers=_auth(created["token"]))
    pass_json = json.loads(unzip(latest.content)["pass.json"])
    assert pass_json["voided"] is True and "barcodes" not in pass_json
    # A new pass gets a new serial
    client.post("/wallet/passes", data={"kind": "player", "team_id": quiz["bears"], "consent": "1"})
    db = factory()
    active = db.query(WalletPass).filter(WalletPass.revoked_at.is_(None)).one()
    assert active.serial != created["serial"]
    db.close()


def test_someone_else_cannot_download_or_revoke_a_pass(client, factory, quiz, apple_env):
    created = make_pass(factory, quiz["anna"], quiz["bears"], "player")
    login(client, quiz["bob"])
    assert client.get(f"/wallet/passes/{created['serial']}/apple").status_code == 404
    assert client.post(f"/wallet/passes/{created['serial']}/revoke").status_code == 404


def test_leaving_the_team_or_deleting_the_account_voids_the_pass(factory, quiz, apple_env):
    created = make_pass(factory, quiz["anna"], quiz["bears"], "team")
    db = factory()
    db.query(TeamMembership).filter_by(user_id=quiz["anna"]).delete()
    db.commit()
    wallet_pass = db.get(WalletPass, created["id"])
    assert not service.is_valid(db, wallet_pass)
    assert service.pass_content(db, wallet_pass).voided
    revoked = service.revoke_user_passes(db, quiz["anna"])
    db.commit()
    assert [p.id for p in revoked] == [created["id"]]
    assert db.get(WalletPass, created["id"]).revoked_at is not None
    db.close()


def test_data_export_lists_passes_without_serial_or_token(factory, quiz, apple_env):
    created = make_pass(factory, quiz["anna"], quiz["bears"], "player")
    db = factory()
    exported = json.dumps(export_user_data(db, db.get(User, quiz["anna"])))
    db.close()
    assert '"wallet_passes"' in exported and '"kind": "player"' in exported
    assert_private(exported, created["serial"], created["token"])


# --------------------------------------------------------------------------- #
# Refresh after a quiz night, APNs push
# --------------------------------------------------------------------------- #

def test_refresh_league_pushes_only_changed_passes(factory, quiz, apple_env, monkeypatch):
    created = make_pass(factory, quiz["anna"], quiz["bears"], "player")
    sent = []
    monkeypatch.setattr(service, "notify_changed", lambda db, passes: sent.extend(p.serial for p in passes))
    db = factory()
    assert service.refresh_league(db, quiz["league"]) == 0
    book_night(db, db.get(League, quiz["league"]), [("Quizzly Bears", 70, ["anna_login"])], date.today())
    assert service.refresh_league(db, quiz["league"]) == 1
    db.close()
    assert sent == [created["serial"]]


def test_schedule_refresh_starts_a_thread_only_with_credentials(monkeypatch, pki):
    started = []

    class FakeThread:
        def __init__(self, **kwargs):
            started.append(kwargs)

        def start(self):
            pass

    monkeypatch.setattr(service.threading, "Thread", FakeThread)
    service.schedule_league_refresh(1)
    assert started == []
    monkeypatch.setenv("GOOGLE_WALLET_ISSUER_ID", ISSUER_ID)
    monkeypatch.setenv("GOOGLE_WALLET_SERVICE_ACCOUNT_JSON", json.dumps({
        "client_email": SA_EMAIL,
        "private_key": pki["google_key"].private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode(),
    }))
    service.schedule_league_refresh(1)
    assert started and started[0]["args"] == (1,)


def test_apns_push_uses_the_pass_type_as_topic(apple_env):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200 if "good" in request.url.path else 410)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    assert apple_wallet.push_update(apple_env, ["good1", "gone", "good1"], client=client) == 1
    assert {c.url.path for c in calls} == {"/3/device/good1", "/3/device/gone"}
    assert all(c.headers["apns-topic"] == PASS_TYPE_ID for c in calls)
    assert all(c.url.host == "api.push.apple.com" for c in calls)
    assert apple_wallet.push_update(None, ["x"]) == 0


# --------------------------------------------------------------------------- #
# Google Wallet
# --------------------------------------------------------------------------- #

def test_google_save_link_is_an_rs256_jwt_with_generic_object(client, factory, quiz, google_env, pki):
    created = make_pass(factory, quiz["anna"], quiz["bears"], "player")
    login(client, quiz["anna"])
    page = client.get("/wallet").text
    assert f"/wallet/passes/{created['serial']}/google" in page
    assert f"/wallet/passes/{created['serial']}/apple" not in page
    response = client.get(f"/wallet/passes/{created['serial']}/google")
    assert response.status_code == 303
    location = response.headers["location"]
    assert location.startswith("https://pay.google.com/gp/v/save/")
    token = location.rsplit("/", 1)[1]
    assert jwt.get_unverified_header(token)["alg"] == "RS256"
    claims = jwt.decode(token, pki["google_key"].public_key(), algorithms=["RS256"], audience="google")
    assert claims["iss"] == SA_EMAIL and claims["typ"] == "savetowallet"
    assert claims["origins"] == ["http://testserver"]
    payload = claims["payload"]
    assert payload["genericClasses"] == [{"id": f"{ISSUER_ID}.leagueledger_pass_v1"}]
    obj = payload["genericObjects"][0]
    assert obj["id"] == f"{ISSUER_ID}.{created['serial']}"
    assert obj["classId"] == f"{ISSUER_ID}.leagueledger_pass_v1"
    assert obj["state"] == "ACTIVE"
    assert obj["barcode"] == {"type": "QR_CODE", "value": f"http://testserver/w/{created['serial']}"}
    assert obj["header"]["defaultValue"]["value"] == "Anna Q"
    assert_private(json.dumps(claims), "anna-secret@example.com", "anna_login", "Schmidt", created["token"])
    assert client.get("/wallet/logo.png").headers["content-type"] == "image/png"


def test_google_patch_is_best_effort(factory, quiz, google_env):
    created = make_pass(factory, quiz["anna"], quiz["bears"], "player")
    calls = []

    def handler(status):
        def respond(request):
            calls.append(request)
            if request.url.host == "oauth2.googleapis.com":
                return httpx.Response(200, json={"access_token": "token-1"})
            return httpx.Response(status, json={})
        return respond

    db = factory()
    wallet_pass = db.get(WalletPass, created["id"])
    assert google_wallet.patch_object(google_env, db, wallet_pass,
                                      client=httpx.Client(transport=httpx.MockTransport(handler(200))))
    patch = calls[-1]
    assert patch.method == "PATCH"
    assert patch.url.path.endswith(f"/genericObject/{ISSUER_ID}.{created['serial']}")
    assert patch.headers["authorization"] == "Bearer token-1"
    assert not google_wallet.patch_object(google_env, db, wallet_pass,
                                          client=httpx.Client(transport=httpx.MockTransport(handler(404))))
    assert not google_wallet.patch_object(None, db, wallet_pass)
    db.close()
