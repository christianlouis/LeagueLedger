#!/usr/bin/env python3
"""MCP server (#178): OAuth flow, token rules, tools and league boundaries."""
import base64
import hashlib
import json
import secrets
from contextlib import asynccontextmanager
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient
from starlette.middleware.sessions import SessionMiddleware

from app.mcp_server.app import CALL_LIMIT, REGISTER_LIMIT, TOKEN_LIMIT, McpApp, McpDispatchMiddleware
from app.mcp_server.oauth import forget_user
from app.models import League, LeagueQuizmaster, McpOAuthGrant, User
from app.security_headers import SecurityHeadersMiddleware
from app.templates_config import templates
from app.views import mcp_consent

APP_DIR = Path(__file__).resolve().parents[3] / "app"

REDIRECT = "https://claude.ai/api/mcp/auth_callback"
SECRET = "unit-test-secret-key-0123456789abcdef-xyz"


@pytest.fixture()
def env(session_factory, monkeypatch):
    monkeypatch.setitem(templates.env.globals, "is_quizmaster", lambda user_id: False)
    REGISTER_LIMIT.reset()
    TOKEN_LIMIT.reset()
    CALL_LIMIT.reset()
    mcp = McpApp(session_factory, SECRET, "https://testserver")

    @asynccontextmanager
    async def lifespan(_app):
        await mcp.start()
        yield
        await mcp.stop()

    app = FastAPI(lifespan=lifespan)
    app.state.mcp = mcp
    app.add_middleware(SessionMiddleware, secret_key="test-secret")
    app.add_middleware(McpDispatchMiddleware, mcp_app=mcp)
    app.add_middleware(SecurityHeadersMiddleware)
    app.mount("/static", StaticFiles(directory=str(APP_DIR / "static")), name="static")
    app.include_router(mcp_consent.router, prefix="/mcp")
    app.dependency_overrides[mcp_consent.get_db] = lambda: (yield from _db(session_factory))

    @app.get("/_test/login/{user_id}")
    async def _login(request: Request, user_id: int):
        request.session["user_id"] = user_id
        return {"ok": True}

    with session_factory() as db:
        alice = User(username="alice", email="alice@example.org", is_active=True)
        bob = User(username="bob", email="bob@example.org", is_active=True)
        rover = League(name="Rover Liga", slug="rover", is_active=True)
        other = League(name="Andere Liga", slug="andere", is_active=True)
        db.add_all([alice, bob, rover, other])
        db.flush()
        db.add(LeagueQuizmaster(league_id=rover.id, user_id=alice.id))
        db.commit()
        ids = {"alice": alice.id, "bob": bob.id, "rover": rover.id, "andere": other.id}

    with TestClient(app, base_url="https://testserver", follow_redirects=False) as client:
        yield client, ids, session_factory


def _db(factory):
    db = factory()
    try:
        yield db
    finally:
        db.close()


def pkce():
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


def register(client, **extra):
    body = {"redirect_uris": [REDIRECT], "client_name": "Claude", **extra}
    response = client.post("/oauth/register", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def authorize(client, reg, challenge, scope="read write"):
    response = client.get("/oauth/authorize", params={
        "response_type": "code", "client_id": reg["client_id"], "redirect_uri": REDIRECT,
        "code_challenge": challenge, "code_challenge_method": "S256", "state": "st4te",
        "scope": scope, "resource": "https://testserver/mcp",
    })
    assert response.status_code == 302, response.text
    consent = response.headers["location"]
    assert consent.startswith("https://testserver/mcp/consent?req=")
    return consent.replace("https://testserver", "")


def approve(client, consent, allow_write=True, decision="allow"):
    req = parse_qs(urlsplit(consent).query)["req"][0]
    data = {"req": req, "decision": decision}
    if allow_write:
        data["allow_write"] = "1"
    return client.post("/mcp/consent", data=data)


def token_request(client, reg, **data):
    data = {"client_id": reg["client_id"], **data}
    if reg.get("client_secret"):
        data["client_secret"] = reg["client_secret"]
    return client.post("/oauth/token", data=data)


def connect(client, user_id, allow_write=True, **reg_extra):
    reg = register(client, **reg_extra)
    verifier, challenge = pkce()
    consent = authorize(client, reg, challenge)
    client.get(f"/_test/login/{user_id}")
    response = approve(client, consent, allow_write=allow_write)
    assert response.status_code == 303
    query = parse_qs(urlsplit(response.headers["location"]).query)
    assert query["state"] == ["st4te"]
    tokens = token_request(client, reg, grant_type="authorization_code", code=query["code"][0],
                           redirect_uri=REDIRECT, code_verifier=verifier)
    assert tokens.status_code == 200, tokens.text
    return reg, tokens.json()


def rpc(client, token, method, params=None, rid=1):
    headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json",
               "MCP-Protocol-Version": "2025-06-18"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return client.post("/mcp", headers=headers,
                       json={"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}})


def call_tool(client, token, name, arguments=None):
    response = rpc(client, token, "tools/call", {"name": name, "arguments": arguments or {}})
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    if not result.get("isError"):
        result["data"] = json.loads(result["content"][0]["text"])
    return result


def test_metadata_points_to_the_oauth_issuer(env):
    client, _, _ = env
    resource = client.get("/.well-known/oauth-protected-resource/mcp").json()
    assert resource["resource"] == "https://testserver/mcp"
    assert resource["authorization_servers"] == ["https://testserver/oauth"]
    for path in ("/.well-known/oauth-authorization-server/oauth", "/.well-known/oauth-authorization-server"):
        meta = client.get(path).json()
        assert meta["issuer"] == "https://testserver/oauth"
        assert meta["registration_endpoint"] == "https://testserver/oauth/register"
        assert meta["code_challenge_methods_supported"] == ["S256"]


def test_mcp_needs_a_token(env):
    client, _, _ = env
    response = rpc(client, None, "tools/list")
    assert response.status_code == 401
    assert "resource_metadata" in response.headers["www-authenticate"]
    assert rpc(client, "nonsense", "tools/list").status_code == 401


def test_full_flow_and_tools(env):
    client, ids, _ = env
    reg, tokens = connect(client, ids["alice"])
    assert tokens["scope"] == "read write"
    names = {tool["name"] for tool in rpc(client, tokens["access_token"], "tools/list").json()["result"]["tools"]}
    assert {"whoami", "list_leagues", "league", "league_table", "list_quiz_nights", "quiz_night",
            "create_quiz_night", "generate_winner_cards"} <= names
    me = call_tool(client, tokens["access_token"], "whoami")["data"]
    assert me["username"] == "alice"
    assert [lg["slug"] for lg in me["managed_leagues"]] == ["rover"]
    leagues = call_tool(client, tokens["access_token"], "list_leagues")["data"]["leagues"]
    assert {lg["slug"]: lg["managed"] for lg in leagues} == {"rover": True, "andere": False}
    table = call_tool(client, tokens["access_token"], "league_table", {"slug": "rover"})
    assert not table.get("isError")
    unknown = call_tool(client, tokens["access_token"], "league_table", {"slug": "nope"})
    assert unknown["isError"]


def test_bob_sees_no_managed_league_of_alice(env):
    client, ids, _ = env
    _, tokens = connect(client, ids["bob"])
    me = call_tool(client, tokens["access_token"], "whoami")["data"]
    assert me["managed_leagues"] == []


def test_code_is_single_use_and_pkce_checked(env):
    client, ids, _ = env
    reg = register(client)
    verifier, challenge = pkce()
    consent = authorize(client, reg, challenge)
    client.get(f"/_test/login/{ids['alice']}")
    code = parse_qs(urlsplit(approve(client, consent).headers["location"]).query)["code"][0]
    wrong = token_request(client, reg, grant_type="authorization_code", code=code, redirect_uri=REDIRECT,
                          code_verifier="x" * 50)
    assert wrong.status_code == 400
    first = token_request(client, reg, grant_type="authorization_code", code=code, redirect_uri=REDIRECT,
                          code_verifier=verifier)
    assert first.status_code == 200
    again = token_request(client, reg, grant_type="authorization_code", code=code, redirect_uri=REDIRECT,
                          code_verifier=verifier)
    assert again.status_code == 400


def test_refresh_rotates_and_old_tokens_die(env):
    client, ids, _ = env
    reg, tokens = connect(client, ids["alice"])
    refreshed = token_request(client, reg, grant_type="refresh_token", refresh_token=tokens["refresh_token"])
    assert refreshed.status_code == 200, refreshed.text
    new = refreshed.json()
    assert rpc(client, tokens["access_token"], "tools/list").status_code == 401
    assert rpc(client, new["access_token"], "tools/list").status_code == 200
    reuse = token_request(client, reg, grant_type="refresh_token", refresh_token=tokens["refresh_token"])
    assert reuse.status_code == 400


def test_public_client_without_secret(env):
    client, ids, _ = env
    reg, tokens = connect(client, ids["alice"], token_endpoint_auth_method="none")
    assert "client_secret" not in reg or reg["client_secret"] is None
    assert rpc(client, tokens["access_token"], "tools/list").status_code == 200


def test_client_secret_is_not_stored(env):
    client, _, factory = env
    reg = register(client)
    assert reg["client_secret"]
    from app.models import McpOAuthClient
    with factory() as db:
        row = db.query(McpOAuthClient).filter_by(client_id=reg["client_id"]).one()
        assert reg["client_secret"] not in str(row.client_metadata)
    wrong = client.post("/oauth/token", data={"client_id": reg["client_id"], "client_secret": "wrong",
                                              "grant_type": "refresh_token", "refresh_token": "x"})
    assert wrong.status_code == 401


def test_read_only_when_write_unticked(env):
    client, ids, factory = env
    _, tokens = connect(client, ids["alice"], allow_write=False)
    assert tokens["scope"] == "read"
    with factory() as db:
        assert db.query(McpOAuthGrant).one().scopes == "read"


def test_deny_returns_access_denied(env):
    client, ids, _ = env
    reg = register(client)
    _, challenge = pkce()
    consent = authorize(client, reg, challenge)
    client.get(f"/_test/login/{ids['alice']}")
    response = approve(client, consent, decision="deny")
    query = parse_qs(urlsplit(response.headers["location"]).query)
    assert query["error"] == ["access_denied"] and "code" not in query


def test_consent_needs_login_and_allows_the_redirect_in_csp(env):
    client, ids, _ = env
    reg = register(client)
    _, challenge = pkce()
    consent = authorize(client, reg, challenge)
    response = client.get(consent)
    assert response.status_code == 303 and response.headers["location"].startswith("/auth/login?next=")
    client.get(f"/_test/login/{ids['alice']}")
    page = client.get(consent)
    assert page.status_code == 200 and "Claude" in page.text
    assert "form-action 'self' https://claude.ai" in page.headers["content-security-policy"]


def test_forged_or_tampered_consent_request_is_refused(env):
    client, ids, _ = env
    client.get(f"/_test/login/{ids['alice']}")
    assert client.get("/mcp/consent?req=forged").status_code == 400
    assert client.post("/mcp/consent", data={"req": "forged", "decision": "allow"}).status_code == 400


def test_registration_rules(env):
    client, _, _ = env
    insecure = client.post("/oauth/register", json={"redirect_uris": ["http://evil.example/cb"]})
    assert insecure.status_code == 400
    local = client.post("/oauth/register", json={"redirect_uris": ["http://localhost:6274/cb"]})
    assert local.status_code == 201


def test_unknown_resource_is_refused(env):
    client, _, _ = env
    reg = register(client)
    _, challenge = pkce()
    response = client.get("/oauth/authorize", params={
        "response_type": "code", "client_id": reg["client_id"], "redirect_uri": REDIRECT,
        "code_challenge": challenge, "code_challenge_method": "S256", "state": "s",
        "resource": "https://other.example/mcp",
    })
    assert response.status_code == 302
    assert "error=invalid_request" in response.headers["location"]


def test_deactivated_or_deleted_user_loses_access(env):
    client, ids, factory = env
    _, tokens = connect(client, ids["alice"])
    with factory() as db:
        db.get(User, ids["alice"]).is_active = False
        db.commit()
    assert rpc(client, tokens["access_token"], "tools/list").status_code == 401
    with factory() as db:
        db.get(User, ids["alice"]).is_active = True
        forget_user(db, ids["alice"])
        db.commit()
    assert rpc(client, tokens["access_token"], "tools/list").status_code == 401


def test_connections_page_and_revoke_only_own(env):
    client, ids, factory = env
    _, tokens = connect(client, ids["alice"])
    with factory() as db:
        grant_id = db.query(McpOAuthGrant).one().id
    client.get(f"/_test/login/{ids['bob']}")
    client.post(f"/mcp/connections/{grant_id}/revoke")
    assert rpc(client, tokens["access_token"], "tools/list").status_code == 200
    client.get(f"/_test/login/{ids['alice']}")
    page = client.get("/mcp/connections")
    assert page.status_code == 200 and "Claude" in page.text
    client.post(f"/mcp/connections/{grant_id}/revoke")
    assert rpc(client, tokens["access_token"], "tools/list").status_code == 401


def test_revoke_endpoint_ends_the_connection(env):
    client, ids, _ = env
    reg, tokens = connect(client, ids["alice"])
    response = client.post("/oauth/revoke", data={"token": tokens["refresh_token"], "client_id": reg["client_id"],
                                                  "client_secret": reg["client_secret"]})
    assert response.status_code == 200
    assert rpc(client, tokens["access_token"], "tools/list").status_code == 401


def test_other_paths_are_not_taken_over(env):
    client, _, _ = env
    # /mcp/consent and /mcp/connections belong to LeagueLedger, not to the MCP app.
    assert client.get("/mcp/connections").status_code == 303


FUTURE = (date.today() + timedelta(days=7)).isoformat()


def test_oauth_write_tools_follow_the_role(env):
    client, ids, _ = env
    _, alice = connect(client, ids["alice"])
    created = call_tool(client, alice["access_token"], "create_quiz_night",
                        {"slug": "rover", "date": FUTURE, "time": "19:00", "name": "Quiz", "venue": "Irish Rover"})
    assert created["data"]["created"] is True
    night_id = created["data"]["night"]["id"]
    again = call_tool(client, alice["access_token"], "create_quiz_night",
                      {"slug": "rover", "date": FUTURE, "time": "19:00", "name": "Quiz", "venue": "Irish Rover"})
    assert again["data"] == {"created": False, "night": created["data"]["night"]}
    upcoming = call_tool(client, alice["access_token"], "list_quiz_nights", {"slug": "rover"})["data"]
    assert [night["id"] for night in upcoming["nights"]] == [night_id]
    cards = call_tool(client, alice["access_token"], "generate_winner_cards", {"slug": "rover", "night_id": night_id})
    assert len(cards["data"]["cards"]) == 4 and "print_url" in cards["data"]
    # alice is quizmaster of rover only
    other = call_tool(client, alice["access_token"], "create_quiz_night",
                      {"slug": "andere", "date": FUTURE, "name": "Quiz", "venue": "Somewhere"})
    assert other["isError"]
    # the night belongs to rover: not reachable through another league
    assert call_tool(client, alice["access_token"], "quiz_night", {"slug": "andere", "night_id": night_id})["isError"]


def test_no_writes_without_role_or_permission(env):
    client, ids, _ = env
    _, bob = connect(client, ids["bob"])
    result = call_tool(client, bob["access_token"], "create_quiz_night",
                       {"slug": "rover", "date": FUTURE, "name": "Quiz", "venue": "Irish Rover"})
    assert result["isError"] and "not quizmaster" in result["content"][0]["text"]
    _, read_only = connect(client, ids["alice"], allow_write=False)
    result = call_tool(client, read_only["access_token"], "create_quiz_night",
                       {"slug": "rover", "date": FUTURE, "name": "Quiz", "venue": "Irish Rover"})
    assert result["isError"] and "'write'" in result["content"][0]["text"]


def _api_key(factory, ids, scopes):
    from app import api_keys

    with factory() as db:
        created = api_keys.create_key(db, db.get(User, ids["alice"]), db.get(League, ids["rover"]), "MCP", scopes)
        db.commit()
        return created.raw


def test_api_key_works_and_stays_in_its_league(env):
    client, ids, factory = env
    key = _api_key(factory, ids, ["read", "nights:write"])
    me = call_tool(client, key, "whoami")["data"]
    assert me["connection"] == "api_key" and [lg["slug"] for lg in me["managed_leagues"]] == ["rover"]
    assert [lg["slug"] for lg in call_tool(client, key, "list_leagues")["data"]["leagues"]] == ["rover"]
    assert call_tool(client, key, "league_table", {"slug": "andere"})["isError"]
    created = call_tool(client, key, "create_quiz_night",
                        {"slug": "rover", "date": FUTURE, "name": "Quiz", "venue": "Irish Rover"})
    assert created["data"]["created"] is True
    cards = call_tool(client, key, "generate_winner_cards",
                      {"slug": "rover", "night_id": created["data"]["night"]["id"]})
    assert cards["isError"] and "cards:write" in cards["content"][0]["text"]


def test_api_key_dies_with_the_role(env):
    client, ids, factory = env
    key = _api_key(factory, ids, ["read"])
    assert rpc(client, key, "tools/list").status_code == 200
    with factory() as db:
        db.query(LeagueQuizmaster).filter_by(user_id=ids["alice"]).delete()
        db.commit()
    assert rpc(client, key, "tools/list").status_code == 401


def test_calls_are_rate_limited_per_user(env, monkeypatch):
    client, ids, _ = env
    _, tokens = connect(client, ids["alice"])
    monkeypatch.setattr(CALL_LIMIT, "max_requests", 2)
    assert rpc(client, tokens["access_token"], "tools/list").status_code == 200
    assert rpc(client, tokens["access_token"], "tools/list").status_code == 200
    assert rpc(client, tokens["access_token"], "tools/list").status_code == 429
