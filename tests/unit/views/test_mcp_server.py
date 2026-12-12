#!/usr/bin/env python3
"""MCP server (#178): the same tokens, scopes and roles as the REST API, over MCP.

Uses the world of test_public_api_v1 (leagues A and B, "Beta Secret" on
everything of B that is not public).
"""
import json
from datetime import date, timedelta

import pytest
from test_public_api_v1 import SECRET, bearer, client, count, factory, world  # noqa: F401  (fixtures)

from app.models import Event, QRCode

HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json",
           "MCP-Protocol-Version": "2025-06-18"}


def rpc(client, token, method, params=None, request_id=1):
    headers = dict(HEADERS)
    if token:
        headers.update(bearer(token))
    return client.post("/mcp", json={"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}},
                       headers=headers)


def call(client, token, tool, **arguments):
    response = rpc(client, token, "tools/call", {"name": tool, "arguments": arguments})
    assert response.status_code == 200, response.text
    return response.json()["result"]


def data_of(result) -> dict:
    return json.loads(result["content"][0]["text"])


def text_of(result) -> str:
    return " ".join(part.get("text", "") for part in result["content"])


def test_mcp_needs_a_valid_token(client, world):
    response = rpc(client, None, "tools/list")
    assert response.status_code == 401 and response.json()["error"] == "authentication_required"
    assert "Bearer" in response.headers["WWW-Authenticate"]
    for key in ("revoked", "expired"):
        assert rpc(client, world["tokens"][key], "tools/list").status_code == 401
    assert rpc(client, "llp_nope", "tools/list").status_code == 401


def test_initialize_and_list_tools(client, world):
    token = world["tokens"]["qm_a_read"]
    init = rpc(client, token, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                             "clientInfo": {"name": "pytest", "version": "1"}})
    assert init.status_code == 200
    assert init.json()["result"]["serverInfo"]["name"] == "leagueledger"
    tools = {tool["name"] for tool in rpc(client, token, "tools/list").json()["result"]["tools"]}
    assert tools == {"whoami", "list_leagues", "league_table", "team_stats", "list_teams", "list_quiz_nights",
                     "quiz_night", "create_quiz_night", "generate_winner_cards"}


def test_read_tools_return_public_data(client, world):
    token = world["tokens"]["qm_a_read"]
    result = call(client, token, "list_leagues")
    assert not result["isError"]
    assert [league["slug"] for league in data_of(result)["leagues"]] == ["liga-a", "liga-b"]
    table = call(client, token, "league_table", league="liga-b")
    assert "Beta Team One" in text_of(table) and SECRET not in text_of(table)
    team = call(client, token, "team_stats", team_id=world["a"]["team1"])
    assert data_of(team)["record"]["wins"] == 1
    me = call(client, token, "whoami")
    assert data_of(me)["token"]["scopes"] == ["read"] and "@" not in text_of(me)


def test_drafts_of_other_leagues_stay_invisible(client, world):
    token = world["tokens"]["qm_a_read"]
    own = call(client, token, "list_quiz_nights", league="liga-a", status="draft")
    assert [night["id"] for night in data_of(own)["nights"]] == [world["a"]["draft"]]
    other = call(client, token, "list_quiz_nights", league="liga-b", status="draft")
    assert data_of(other)["nights"] == []
    night = call(client, token, "quiz_night", night_id=world["b"]["draft"])
    assert night["isError"] and "unknown_night" in text_of(night) and SECRET not in text_of(night)


def test_pinned_token_cannot_reach_another_league(client, world):
    token = world["tokens"]["admin_pinned_a"]
    assert [league["slug"] for league in
            data_of(call(client, token, "list_leagues"))["leagues"]] == ["liga-a"]
    for tool, args in (("league_table", {"league": "liga-b"}), ("team_stats", {"team_id": world["b"]["team1"]}),
                       ("list_quiz_nights", {"league": "liga-b"}), ("quiz_night", {"night_id": world["b"]["published"]}),
                       ("generate_winner_cards", {"night_id": world["b"]["published"]})):
        result = call(client, token, tool, **args)
        assert result["isError"] and "league_not_in_token_scope" in text_of(result), tool


DAY = (date.today() + timedelta(days=40)).isoformat()


@pytest.mark.parametrize("key, league, venue, error", [
    ("qm_a_read", "liga-a", "Pub Alpha", "insufficient_scope"),
    ("qm_a_write", "liga-b", "Pub Beta", "forbidden"),
    ("outsider_write", "liga-a", "Pub Alpha", "forbidden"),
    ("admin_pinned_a", "liga-b", "Pub Beta", "league_not_in_token_scope"),
])
def test_create_quiz_night_outside_scope_is_refused(client, factory, world, key, league, venue, error):
    before = count(factory, Event)
    result = call(client, world["tokens"][key], "create_quiz_night", league=league, venue=venue, date=DAY)
    assert result["isError"] and error in text_of(result)
    assert count(factory, Event) == before


def test_create_quiz_night_and_winner_cards_in_own_league(client, factory, world):
    token = world["tokens"]["qm_a_write"]
    result = call(client, token, "create_quiz_night", league="liga-a", venue="Pub Alpha", date=DAY, time="19:30",
                  name="MCP Night")
    assert not result["isError"], text_of(result)
    assert data_of(result)["status"] == "planned"
    assert count(factory, Event, name="MCP Night") == 1

    refused = call(client, token, "generate_winner_cards", night_id=world["b"]["published"])
    assert refused["isError"] and count(factory, QRCode) == 0
    cards = call(client, token, "generate_winner_cards", night_id=world["a"]["published"])
    assert not cards["isError"]
    assert len(data_of(cards)["cards"]) == 4


def test_mcp_requests_count_against_the_token_rate_limit(client, world, monkeypatch):
    monkeypatch.setenv("API_RATE_LIMIT_TOKEN", "2")
    token = world["tokens"]["qm_b_write"]
    statuses = [rpc(client, token, "tools/list").status_code for _ in range(3)]
    assert statuses == [200, 200, 429]
