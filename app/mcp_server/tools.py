"""MCP tools of LeagueLedger (#178, #282, #283).

The tools are thin wrappers around ``app.public_api`` (the service layer of the
public API v1, #177), so MCP and REST show the same data under the same rules.

Two kinds of bearer token reach the tools (see ``app.mcp_server.app``):

* **OAuth** (Claude connector etc.): acts as the user. Scope ``read`` always,
  ``write`` if the user allowed it; every league the user can see.
* **API key** ``ll_...`` (#177): bound to one league, scopes ``read``,
  ``nights:write``, ``cards:write``; acts with the rights of its creator.

Either way the user's *current* roles decide on every call (admin,
quizmaster, publican), never the token alone. A league-bound key never sees
another league. Tools are sync functions; the SDK runs them in a worker thread.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date as Date
from datetime import time as Time
from typing import Callable, List, Optional

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from sqlalchemy.orm import Session

from .. import admin_audit, public_api
from ..api_keys import SCOPE_CARDS_WRITE, SCOPE_NIGHTS_WRITE
from ..models import Event, League, User
from ..public_api import ApiError
from ..quiz_results import can_enter_results, quizmaster_scopes
from .oauth import SCOPE_READ, SCOPE_WRITE

INSTRUCTIONS = (
    "LeagueLedger runs pub quiz leagues: leagues, seasons, quiz nights, teams and their points. "
    "Start with list_leagues for the league slugs; league_table shows standings, list_quiz_nights and "
    "quiz_night the nights and results. whoami shows what the signed-in user manages: create_quiz_night "
    "and generate_winner_cards only work there and only if the connection may change data."
)
READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)

# Error codes of public_api / the REST API, explained for the model.
MESSAGES = {
    "unknown_league": "Unknown league. Use list_leagues for the slugs.",
    "unknown_night": "Unknown quiz night in this league (drafts and other leagues' nights are not visible).",
    "invalid_when": "when must be 'upcoming' or 'past'.",
    "missing_venue": "A venue is needed for this league.",
    "missing_name": "A name for the night is needed.",
    "in_past": "The date is in the past.",
    "frozen": "The league is frozen and takes no new nights.",
    "too_long": "The date is too far ahead for the season plan.",
}


@dataclass
class Caller:
    user: User
    scopes: List[str]
    client_id: str
    league_id: Optional[int] = None  # set for league-bound API keys

    @property
    def is_api_key(self) -> bool:
        return self.client_id.startswith("api-key:")

    def check_league(self, league: League) -> None:
        if self.league_id is not None and league.id != self.league_id:
            raise ToolError("This API key belongs to another league.")

    def require_read(self) -> None:
        if SCOPE_READ not in self.scopes:
            raise ToolError("This connection may not read data.")

    def require_write(self, scope: str) -> None:
        """``scope`` is the API-key scope; OAuth connections need ``write``."""
        needed = scope if self.is_api_key else SCOPE_WRITE
        if needed not in self.scopes:
            raise ToolError(f"This connection was not granted '{needed}'. "
                            "Reconnect LeagueLedger and allow changing data (or use a key with that scope).")

    def audit_marker(self) -> dict:
        return {"mcp_client": [None, self.client_id[:64]]}


def current_caller(db: Session) -> Caller:
    token = get_access_token()
    if token is None or not token.subject:
        raise ToolError("Not signed in.")
    user = db.get(User, int(token.subject))
    if user is None or user.is_active is False:
        raise ToolError("This LeagueLedger account is not active.")
    league_id = (token.claims or {}).get("league_id")
    return Caller(user=user, scopes=list(token.scopes or []), client_id=token.client_id,
                  league_id=int(league_id) if league_id is not None else None)


def _league(db: Session, caller: Caller, slug: str) -> League:
    league = public_api.get_league(db, slug)
    caller.check_league(league)
    return league


def _run(session_factory: Callable[[], Session], fn):
    """Open a session, resolve the caller, turn API errors into tool errors."""
    with session_factory() as db:
        caller = current_caller(db)
        try:
            return fn(db, caller)
        except ApiError as exc:
            db.rollback()
            raise ToolError(MESSAGES.get(exc.code, exc.code)) from exc


def _parse_date(value: str) -> Date:
    try:
        return Date.fromisoformat((value or "").strip())
    except ValueError as exc:
        raise ToolError("date must be YYYY-MM-DD.") from exc


def _parse_time(value: Optional[str]) -> Optional[Time]:
    if not value:
        return None
    try:
        return Time.fromisoformat(value.strip())
    except ValueError as exc:
        raise ToolError("time must be HH:MM.") from exc


def build_server(session_factory: Callable[[], Session], base_url: str = "") -> MCPServer:
    base_url = base_url.rstrip("/")
    server = MCPServer(name="leagueledger", title="LeagueLedger", instructions=INSTRUCTIONS,
                       website_url=base_url or None)

    @server.tool(annotations=READ_ONLY)
    def whoami() -> dict:
        """The signed-in user, the permissions of this connection and the leagues/venues
        the user manages (as admin, quizmaster or publican)."""
        def run(db, caller):
            caller.require_read()
            managed = [
                {"slug": scope.league.slug, "name": scope.league.name, "all_venues": bool(scope.all_venues),
                 "venues": list(scope.venues), "publican_venues": list(scope.publican_venues)}
                for scope in quizmaster_scopes(db, caller.user)
                if caller.league_id is None or scope.league.id == caller.league_id
            ]
            return {"username": caller.user.username, "is_admin": bool(caller.user.is_admin),
                    "connection": "api_key" if caller.is_api_key else "oauth",
                    "permissions": caller.scopes, "managed_leagues": managed}
        return _run(session_factory, run)

    @server.tool(annotations=READ_ONLY)
    def list_leagues() -> dict:
        """Public leagues with name, slug, pub and link; ``managed`` marks the user's own."""
        def run(db, caller):
            caller.require_read()
            managed = {scope.league.id for scope in quizmaster_scopes(db, caller.user)}
            leagues = public_api.visible_leagues_query(db).order_by(League.name).all()
            return {"leagues": [
                {**public_api.league_summary(league, base_url), "managed": league.id in managed}
                for league in leagues if caller.league_id is None or league.id == caller.league_id
            ]}
        return _run(session_factory, run)

    @server.tool(annotations=READ_ONLY)
    def league(slug: str) -> dict:
        """One league: pub, seasons (with the current one) and its links."""
        def run(db, caller):
            caller.require_read()
            return public_api.league_detail(db, _league(db, caller, slug), base_url)
        return _run(session_factory, run)

    @server.tool(annotations=READ_ONLY)
    def league_table(slug: str, timeframe: str = "season", season: Optional[str] = None,
                     venue: Optional[str] = None, limit: int = 20) -> dict:
        """Standings of a league (teams, guests, players) as on the league page.

        timeframe: season (default), week, month or all. season: a season id for an
        earlier season. venue: only nights at this venue. limit: rows per table (1-200).
        """
        if timeframe not in ("season", "week", "month", "all"):
            raise ToolError("timeframe must be season, week, month or all.")

        def run(db, caller):
            caller.require_read()
            return public_api.league_standings(db, _league(db, caller, slug), timeframe, season,
                                               venue=venue, limit=limit)
        return _run(session_factory, run)

    @server.tool(annotations=READ_ONLY)
    def list_quiz_nights(slug: str, when: str = "upcoming", venue: Optional[str] = None,
                         limit: int = 20, offset: int = 0) -> dict:
        """Quiz nights of a league. when: upcoming (planned nights) or past (published
        nights with winners). Use quiz_night for the full results of one night."""
        def run(db, caller):
            caller.require_read()
            return public_api.list_nights(db, _league(db, caller, slug), when, venue, limit, offset, base_url)
        return _run(session_factory, run)

    @server.tool(annotations=READ_ONLY)
    def quiz_night(slug: str, night_id: int) -> dict:
        """One quiz night with all teams, placements, quiz and league points and round scores."""
        def run(db, caller):
            caller.require_read()
            return public_api.night_detail(db, _league(db, caller, slug), int(night_id), base_url)
        return _run(session_factory, run)

    @server.tool(annotations=WRITE)
    def create_quiz_night(slug: str, date: str, name: str, time: Optional[str] = None,
                          venue: Optional[str] = None, quizmaster: Optional[str] = None) -> dict:
        """Plan a quiz night in the season plan (like the season plan form).

        date: YYYY-MM-DD (today or later). time: HH:MM start. venue: needed for leagues
        without a pub (a pub's league always plays at the pub). Calling it again for the
        same venue and day returns the existing night instead of a second one.
        Needs permission to change data and the quizmaster/publican/admin role there.
        """
        day, start = _parse_date(date), _parse_time(time)

        def run(db, caller):
            caller.require_write(SCOPE_NIGHTS_WRITE)
            league_row = _league(db, caller, slug)
            place = public_api.night_venue(league_row, venue)
            if not can_enter_results(db, caller.user, league_row.id, place):
                raise ToolError("You are not quizmaster, publican or admin for this league/venue.")
            data, created = public_api.create_night(
                db, league_row,
                public_api.NightRequest(venue=place, day=day, start_time=start, name=name, quizmaster=quizmaster),
                base_url,
            )
            if not created:
                db.rollback()
                return {"created": False, "night": data}
            event = db.get(Event, data["id"])
            admin_audit.audit(db, caller.user, admin_audit.CREATE, event,
                              {**admin_audit.created(event), **caller.audit_marker()})
            db.commit()
            return {"created": True, "night": data}
        return _run(session_factory, run)

    @server.tool(annotations=WRITE)
    def generate_winner_cards(slug: str, night_id: int) -> dict:
        """The night's winner cards (1st, 2nd, 3rd place and estimate question) with their
        QR codes and links; created on the first call, the same cards afterwards.
        Needs permission to change data and the right to run that night."""
        from ..winner_cards import can_print_winner_cards, ensure_winner_cards

        def run(db, caller):
            caller.require_write(SCOPE_CARDS_WRITE)
            league_row = _league(db, caller, slug)
            event = public_api.get_league_night(db, league_row, int(night_id))
            if not can_print_winner_cards(db, caller.user, event):
                raise ToolError("You may not print winner cards for this night.")
            cards = ensure_winner_cards(db, event)  # idempotent, commits
            data = {"night": event.id, "cards": public_api.winner_cards_json(cards, base_url)}
            if caller.is_api_key:  # the PDF endpoint of the API takes the same key
                data["pdf_url"] = f"{base_url}/api/v1/leagues/{league_row.slug}/nights/{event.id}/winner-cards.pdf"
            else:
                data["print_url"] = f"{base_url}/quizmaster/"  # "Gewinnerkarten" button of the night
            return data
        return _run(session_factory, run)

    return server
