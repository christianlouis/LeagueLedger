"""MCP tools of LeagueLedger (#178, #282, #283).

Every tool resolves the caller from the OAuth token (``subject`` = user id) and
checks the user's *current* roles on each call, so a removed quizmaster or a
deactivated account loses access immediately. Data of a league that is not
public (drafts, check-ins, e-mail addresses) is only returned for leagues the
user manages; public tables are what anyone sees on the website anyway.

Tools are plain sync functions: the SDK runs them in a worker thread, so the
blocking SQLAlchemy calls do not stall the event loop.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, List, Optional

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from sqlalchemy.orm import Session

from ..league_tables import build_tables, standings_window, tables_json
from ..models import League, User
from ..quiz_results import quizmaster_scopes
from ..schedule import next_nights_json, upcoming_nights
from .oauth import SCOPE_READ

INSTRUCTIONS = (
    "LeagueLedger runs pub quiz leagues: leagues, seasons, quiz nights, teams and their points. "
    "Use list_leagues to find a league's slug, then league_table for its standings. whoami shows "
    "which leagues and venues the signed-in user manages; write tools only work there."
)
MAX_ROWS = 100
READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=False)


@dataclass
class Caller:
    user: User
    scopes: List[str]

    def require(self, scope: str) -> None:
        if scope not in self.scopes:
            raise ToolError(f"This connection was not granted the '{scope}' permission. "
                            "Reconnect LeagueLedger and allow it.")


def current_caller(db: Session) -> Caller:
    token = get_access_token()
    if token is None or not token.subject:
        raise ToolError("Not signed in.")
    user = db.get(User, int(token.subject))
    if user is None or user.is_active is False:
        raise ToolError("This LeagueLedger account is not active.")
    return Caller(user=user, scopes=list(token.scopes or []))


def public_leagues(db: Session) -> List[League]:
    return (db.query(League)
            .filter(League.is_active == True, League.pub_group_id.is_(None))  # noqa: E712
            .order_by(League.name).all())


def managed_leagues(db: Session, user: User) -> dict:
    """{league_id: {"all_venues": bool, "venues": [...], "publican_venues": [...]}}"""
    return {
        scope.league.id: {
            "all_venues": bool(scope.all_venues),
            "venues": list(scope.venues),
            "publican_venues": list(scope.publican_venues),
        }
        for scope in quizmaster_scopes(db, user)
    }


def build_server(session_factory: Callable[[], Session]) -> MCPServer:
    server = MCPServer(name="leagueledger", title="LeagueLedger", instructions=INSTRUCTIONS,
                       website_url="https://app.leagueledger.net")

    @server.tool(annotations=READ_ONLY)
    def whoami() -> dict:
        """The signed-in LeagueLedger user, the permissions of this connection and the
        leagues/venues the user manages (as admin, quizmaster or publican)."""
        with session_factory() as db:
            caller = current_caller(db)
            caller.require(SCOPE_READ)
            managed = managed_leagues(db, caller.user)
            leagues = {league.id: league for league in db.query(League).filter(League.id.in_(managed)).all()} \
                if managed else {}
            return {
                "username": caller.user.username,
                "is_admin": bool(caller.user.is_admin),
                "permissions": caller.scopes,
                "managed_leagues": [
                    {"slug": leagues[league_id].slug, "name": leagues[league_id].name, **rights}
                    for league_id, rights in managed.items() if league_id in leagues
                ],
            }

    @server.tool(annotations=READ_ONLY)
    def list_leagues() -> dict:
        """All public leagues with name and slug; ``managed`` marks the ones the user runs."""
        with session_factory() as db:
            caller = current_caller(db)
            caller.require(SCOPE_READ)
            managed = managed_leagues(db, caller.user)
            return {"leagues": [
                {"name": league.name, "slug": league.slug, "managed": league.id in managed}
                for league in public_leagues(db)
            ]}

    @server.tool(annotations=READ_ONLY)
    def league_table(slug: str, timeframe: str = "season", season: Optional[str] = None,
                     venue: Optional[str] = None, limit: int = 20) -> dict:
        """Public standings of a league (teams and players) plus the next quiz nights.

        timeframe: season (default), week, month or all. season: a season id to show
        an earlier season. venue: only nights at this venue. limit: rows per table (1-100).
        """
        if timeframe not in ("season", "week", "month", "all"):
            raise ToolError("timeframe must be season, week, month or all.")
        limit = max(1, min(int(limit), MAX_ROWS))
        with session_factory() as db:
            caller = current_caller(db)
            caller.require(SCOPE_READ)
            league = next((lg for lg in public_leagues(db) if lg.slug == (slug or "").strip()), None)
            if league is None:
                raise ToolError(f"Unknown league '{slug}'. Use list_leagues for the slugs.")
            window = standings_window(db, league, timeframe, season)
            data = tables_json(league, build_tables(db, league, window, venue=venue))
            data["teams"] = data["teams"][:limit]
            data["players"] = data["players"][:limit]
            data["next_nights"] = next_nights_json(upcoming_nights(db, league.id, venue=venue, limit=5))
            return data

    return server
