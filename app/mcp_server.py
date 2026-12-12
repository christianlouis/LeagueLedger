"""MCP server (#178): LeagueLedger operations as Model Context Protocol tools.

Mounted in the app at ``/mcp`` (streamable HTTP, JSON responses, stateless:
every request stands alone, so both replicas serve any request and nothing
lives in memory between calls). Authentication is the same personal API
token as the REST API (``Authorization: Bearer llp_...``); a token is
required here. Every tool calls the same functions as ``/api/v1``
(``app.public_api``), so scopes, league pinning and the user's roles apply
exactly as there. Client setup: docs/integrations/mcp.md.
"""
from __future__ import annotations

import logging
from typing import Optional

from fastapi.concurrency import run_in_threadpool
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from starlette.types import Receive, Scope, Send

from . import public_api
from .api_tokens import AuthError, Principal, authenticate, hit
from .calendar_feed import public_base_url
from .db import SessionLocal
from .models import ApiToken
from .public_api import ApiError

logger = logging.getLogger(__name__)
# The SDK logs every stateless request at INFO; keep the app log readable.
logging.getLogger("mcp.server.streamable_http_manager").setLevel(logging.WARNING)
logging.getLogger("mcp.server.streamable_http").setLevel(logging.WARNING)

STATE_KEY = "leagueledger_api_token_id"
MAX_BODY_BYTES = 64 * 1024

INSTRUCTIONS = (
    "LeagueLedger runs pub quiz leagues. Leagues are addressed by slug (list_leagues). "
    "Quiz nights have a status: published (counts in the tables), planned (announced), "
    "draft or cancelled (only visible to the people who run the venue). "
    "Write tools need a token with the write scope and the user's quizmaster or publican "
    "role at that venue. Never guess a league slug or night id; look them up first."
)

server = MCPServer(
    "leagueledger",
    title="LeagueLedger",
    instructions=INSTRUCTIONS,
    version=public_api.API_VERSION,
)


# --------------------------------------------------------------------------- #
# Plumbing: principal and database per tool call
# --------------------------------------------------------------------------- #

def _call(ctx: Context, operation):
    """Run ``operation(db, principal, base_url)`` for the token of this HTTP request."""
    request = ctx.request_context.request
    token_id = request.scope.get("state", {}).get(STATE_KEY) if request is not None else None
    if token_id is None:  # pragma: no cover - the ASGI wrapper refuses requests without a token
        raise ToolError("authentication_required")
    db = SessionLocal()
    try:
        token = db.get(ApiToken, token_id)
        principal = Principal(user=token.user, token=token)
        return operation(db, principal, public_base_url(request))
    except ApiError as exc:
        db.rollback()
        detail = f": {exc.detail}" if isinstance(exc.detail, str) else ""
        raise ToolError(f"{exc.code}{detail}") from None
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# Tools
# --------------------------------------------------------------------------- #

@server.tool()
def whoami(ctx: Context) -> dict:
    """The account and token this connection uses: name, scopes, pinned league."""
    return _call(ctx, lambda db, principal, base: public_api.whoami(principal))


@server.tool()
def list_leagues(ctx: Context) -> dict:
    """All leagues this token can see, with slug, name, pub and public URL."""
    return _call(ctx, lambda db, principal, base: {"leagues": public_api.list_leagues(db, principal, base)})


@server.tool()
def league_table(ctx: Context, league: str, season: Optional[str] = None, timeframe: Optional[str] = None,
                 venue: Optional[str] = None, halfway: bool = False, limit: int = 50) -> dict:
    """League table (teams and players) of a league.

    league: league slug. season: season id or name (default: current season).
    timeframe: "season", "month", "week" or "all". venue: only nights at this venue.
    halfway: standings at the season's halfway date. limit: rows per table (max 200).
    """
    return _call(ctx, lambda db, principal, base: public_api.standings(
        db, principal, league, season=season, timeframe=timeframe, stage="halfway" if halfway else "full",
        venue=venue, limit=limit))


@server.tool()
def team_stats(ctx: Context, team_id: int) -> dict:
    """A team's season standing, record (nights, wins, average) and recent nights."""
    return _call(ctx, lambda db, principal, base: public_api.team_detail(db, principal, team_id, base))


@server.tool()
def list_teams(ctx: Context, league: str) -> dict:
    """Teams of a league (id and name), to look up a team_id."""
    return _call(ctx, lambda db, principal, base: public_api.list_teams(db, principal, league, base))


@server.tool()
def list_quiz_nights(ctx: Context, league: str, status: str = "published", since: Optional[str] = None,
                     until: Optional[str] = None, limit: int = 20, with_results: bool = False) -> dict:
    """Quiz nights of a league.

    status: "published" (default, newest first), "planned" (soonest first), "draft" or "cancelled"
    (only nights the user runs). since/until: ISO dates. with_results: include each night's results.
    """
    return _call(ctx, lambda db, principal, base: public_api.list_nights(
        db, principal, league, base, status=status, since=since, until=until, limit=limit,
        with_results=with_results))


@server.tool()
def quiz_night(ctx: Context, night_id: int) -> dict:
    """One quiz night with its results (placement, team, quiz and league points)."""
    return _call(ctx, lambda db, principal, base: public_api.night_detail(db, principal, night_id, base))


@server.tool()
def create_quiz_night(ctx: Context, league: str, venue: str, date: str, time: Optional[str] = None,
                      name: Optional[str] = None, quizmaster: Optional[str] = None) -> dict:
    """Announce a quiz night (status "planned", no results yet) in the season plan.

    Needs the write scope and the quizmaster or publican role at the venue.
    date: ISO date (today or later). time: "HH:MM" (default 19:00). name: e.g. "Pub Quiz".
    Results are entered later on the quizmaster page or by the results webhook.
    """
    return _call(ctx, lambda db, principal, base: public_api.create_night(
        db, principal, league, base, venue, date, start_time=time, name=name, quizmaster=quizmaster))


@server.tool()
def generate_winner_cards(ctx: Context, night_id: int) -> dict:
    """The QR code set of a night's winner cards (1st, 2nd, 3rd place, estimate question).

    Creates the codes on first use (idempotent). Needs the write scope and the right to
    enter or correct that night's results. Returns redeem URLs and the print page.
    """
    return _call(ctx, lambda db, principal, base: public_api.winner_cards(db, principal, night_id, base))


# --------------------------------------------------------------------------- #
# ASGI endpoint
# --------------------------------------------------------------------------- #

def _json(send_status: int, body: dict, headers: Optional[dict] = None):
    from starlette.responses import JSONResponse

    return JSONResponse(body, status_code=send_status,
                        headers={"Cache-Control": "no-store", **(headers or {})})


def _client_ip(scope: Scope) -> str:
    client = scope.get("client")
    return client[0] if client else "unknown"


def _authorize(authorization: Optional[str], ip: str):
    """(token id, None) or (None, error response); runs in a worker thread."""
    db = SessionLocal()
    try:
        try:
            principal = authenticate(db, authorization)
        except AuthError as exc:
            return None, _json(401, {"error": exc.code},
                               {"WWW-Authenticate": 'Bearer realm="leagueledger", error="invalid_token"'})
        if not principal.authenticated:
            return None, _json(401, {"error": "authentication_required"},
                               {"WWW-Authenticate": 'Bearer realm="leagueledger"'})
        rate = hit(db, principal.rate_bucket(ip), principal.rate_limit())
        if not rate.allowed:
            return None, _json(429, {"error": "rate_limited"}, rate.headers())
        return principal.token.id, None
    finally:
        db.close()


class MCPEndpoint:
    """``/mcp``: checks the bearer token, then hands the request to the SDK.

    A fresh stateless session manager per request: no task group or session
    survives the request, which suits two replicas behind one service and the
    app's lack of a lifespan hook.
    """

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":  # pragma: no cover
            return
        headers = {key.decode("latin-1").lower(): value.decode("latin-1") for key, value in scope["headers"]}
        token_id, error = await run_in_threadpool(_authorize, headers.get("authorization"), _client_ip(scope))
        if error is not None:
            await error(scope, receive, send)
            return
        try:
            if int(headers.get("content-length") or 0) > MAX_BODY_BYTES:
                await _json(413, {"error": "payload_too_large"})(scope, receive, send)
                return
        except ValueError:
            await _json(400, {"error": "invalid_content_length"})(scope, receive, send)
            return
        scope.setdefault("state", {})[STATE_KEY] = token_id
        manager = StreamableHTTPSessionManager(
            app=server._lowlevel_server,
            stateless=True,
            json_response=True,
            # Bearer tokens, no cookies: DNS rebinding cannot borrow a browser's login here.
            security_settings=TransportSecuritySettings(enable_dns_rebinding_protection=False),
            max_request_body_size=MAX_BODY_BYTES,
        )
        async with manager.run():
            await manager.handle_request(scope, receive, send)


endpoint = MCPEndpoint()


def tool_names() -> list:
    return sorted(tool.name for tool in server._tool_manager.list_tools())
