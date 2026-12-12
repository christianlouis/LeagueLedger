"""Builds the ASGI app behind ``/mcp`` and the OAuth endpoints (#178, #280).

The MCP SDK brings the protocol routes; LeagueLedger already has ``/register``
(sign-up) at its root, so the OAuth endpoints live under ``/oauth`` (issuer
``<base>/oauth``). Metadata is served at the RFC 8414 path-inserted location
and at the root location, so clients that only try one of them still work.

``McpDispatchMiddleware`` sits in front of the session/CSRF middleware: MCP and
OAuth requests carry bearer tokens or client credentials, never the session
cookie, and get their own CORS handling from the SDK.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Callable, Optional

from mcp.server.auth.middleware.auth_context import AuthContextMiddleware
from mcp.server.auth.middleware.bearer_auth import BearerAuthBackend, RequireAuthMiddleware
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.routes import build_resource_metadata_url, create_auth_routes, create_protected_resource_routes
from mcp.server.auth.settings import ClientRegistrationOptions, RevocationOptions
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import AnyHttpUrl
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.authentication import AuthenticationMiddleware
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route
from starlette.types import ASGIApp, Receive, Scope, Send

from .. import api_keys
from ..utils.rate_limit import RateLimiter
from .oauth import SCOPES, LeagueLedgerOAuthProvider
from .tools import build_server

logger = logging.getLogger(__name__)

OAUTH_PREFIX = "/oauth"
MCP_PATH = "/mcp"
WELL_KNOWN_AS = "/.well-known/oauth-authorization-server"
WELL_KNOWN_PR = "/.well-known/oauth-protected-resource"

# Per client IP: registration is rare, token calls happen hourly per connection.
REGISTER_LIMIT = RateLimiter(max_requests=10, window_seconds=3600)
TOKEN_LIMIT = RateLimiter(max_requests=60, window_seconds=300)
# Per user on /mcp (same budget as an API key on /api/v1). Counted per app
# instance, like the other in-process limiters.
CALL_LIMIT = RateLimiter(max_requests=600, window_seconds=60)


def is_mcp_path(path: str) -> bool:
    return (
        path == MCP_PATH
        or path.startswith(OAUTH_PREFIX + "/")
        or path.startswith(WELL_KNOWN_AS)
        or path.startswith(WELL_KNOWN_PR)
    )


def _client_ip(scope: Scope) -> str:
    # Behind the ingress the real IP arrives via uvicorn's proxy headers handling.
    client = scope.get("client")
    return client[0] if client else "unknown"


class _RateLimited:
    """Wraps an endpoint ASGI app with a per-IP rate limit."""

    def __init__(self, app: ASGIApp, limiter: RateLimiter, name: str):
        self.app, self.limiter, self.name = app, limiter, name

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("method") != "OPTIONS" and not self.limiter.allow(f"{self.name}:{_client_ip(scope)}"):
            await JSONResponse({"error": "slow_down", "error_description": "too many requests"},
                               status_code=429, headers={"Retry-After": "60"})(scope, receive, send)
            return
        await self.app(scope, receive, send)


class TokenVerifier:
    """Accepts OAuth access tokens of this server and API keys ``ll_...`` (#177).

    An API key becomes an ``AccessToken`` with its scopes and its league in
    ``claims["league_id"]``; ``app.api_keys.authenticate`` already refuses
    revoked/expired keys and keys whose creator lost the rights.
    """

    def __init__(self, provider: LeagueLedgerOAuthProvider, session_factory: Callable):
        self.provider = provider
        self.session_factory = session_factory

    def _api_key(self, token: str) -> Optional[AccessToken]:
        with self.session_factory() as db:
            key = api_keys.authenticate(db, token)
            if key is None:
                return None
            db.commit()  # last_used_at
            return AccessToken(token=token, client_id=f"api-key:{key.prefix}", scopes=list(key.scopes or []),
                               subject=str(key.user_id), claims={"league_id": key.league_id})

    async def verify_token(self, token: str) -> Optional[AccessToken]:
        if token.startswith(api_keys.KEY_PREFIX):
            access = await asyncio.to_thread(self._api_key, token)
        else:
            access = await self.provider.load_access_token(token)
        return access


class McpApp:
    """The MCP Starlette app plus the session manager it needs running."""

    def __init__(self, session_factory: Callable, secret_key: str, base_url: str,
                 trusted_origins: Optional[list] = None):
        base_url = base_url.rstrip("/")
        self.provider = LeagueLedgerOAuthProvider(session_factory, secret_key, base_url,
                                                  trusted_origins=trusted_origins)
        self.server = build_server(session_factory, base_url)
        self.session_manager = StreamableHTTPSessionManager(
            app=self.server._lowlevel_server,
            json_response=True,
            stateless=True,
            # DNS-rebinding protection guards servers on localhost that trust the
            # network position; this one is public and every call needs a bearer
            # token (no ambient cookie), so Host/Origin checks would add nothing.
            security_settings=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        )
        issuer = AnyHttpUrl(base_url + OAUTH_PREFIX)
        resource = AnyHttpUrl(base_url + MCP_PATH)

        auth_routes = create_auth_routes(
            provider=self.provider,
            issuer_url=issuer,
            client_registration_options=ClientRegistrationOptions(
                enabled=True, valid_scopes=SCOPES, default_scopes=SCOPES),
            revocation_options=RevocationOptions(enabled=True),
        )
        routes = []
        oauth_routes = []
        for route in auth_routes:
            if route.path == WELL_KNOWN_AS:
                # RFC 8414 §3: issuer with a path -> path-inserted location, plus root for lenient clients.
                routes.append(Route(WELL_KNOWN_AS + OAUTH_PREFIX, endpoint=route.endpoint, methods=route.methods))
                routes.append(Route(WELL_KNOWN_AS, endpoint=route.endpoint, methods=route.methods))
            elif route.path == "/register":
                oauth_routes.append(Route(route.path, endpoint=_RateLimited(route.endpoint, REGISTER_LIMIT, "register"),
                                          methods=route.methods))
            elif route.path == "/token":
                oauth_routes.append(Route(route.path, endpoint=_RateLimited(route.endpoint, TOKEN_LIMIT, "token"),
                                          methods=route.methods))
            else:
                oauth_routes.append(route)
        routes.append(Mount(OAUTH_PREFIX, routes=oauth_routes))
        routes.extend(create_protected_resource_routes(
            resource_url=resource, authorization_servers=[issuer], scopes_supported=SCOPES,
            resource_name="LeagueLedger",
        ))

        async def handle_mcp(scope: Scope, receive: Receive, send: Send) -> None:
            user = scope.get("user")
            subject = getattr(getattr(user, "access_token", None), "subject", None)
            if not CALL_LIMIT.allow(f"user:{subject}"):
                await JSONResponse({"error": "rate_limited"}, status_code=429,
                                   headers={"Retry-After": "60"})(scope, receive, send)
                return
            await self.session_manager.handle_request(scope, receive, send)

        routes.append(Route(MCP_PATH, endpoint=RequireAuthMiddleware(
            handle_mcp, [], build_resource_metadata_url(resource)), methods=["GET", "POST", "DELETE"]))
        self.asgi = Starlette(routes=routes, middleware=[
            Middleware(AuthenticationMiddleware, backend=BearerAuthBackend(TokenVerifier(self.provider, session_factory))),
            Middleware(AuthContextMiddleware),
        ])
        self._runner: Optional[asyncio.Task] = None
        self._stop: Optional[asyncio.Event] = None

    async def start(self) -> None:
        """Run the session manager's task group in the background."""
        if self._runner is not None:
            return
        started, self._stop = asyncio.Event(), asyncio.Event()

        async def run():
            async with self.session_manager.run():
                started.set()
                await self._stop.wait()

        self._runner = asyncio.create_task(run())
        await started.wait()

    async def stop(self) -> None:
        if self._runner is None:
            return
        self._stop.set()
        with contextlib.suppress(Exception):
            await self._runner
        self._runner = None


class McpDispatchMiddleware:
    """Hands MCP/OAuth paths to the MCP app, everything else to LeagueLedger."""

    def __init__(self, app: ASGIApp, mcp_app: McpApp):
        self.app = app
        self.mcp_app = mcp_app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and is_mcp_path(scope.get("path", "")):
            await self.mcp_app.asgi(scope, receive, send)
            return
        await self.app(scope, receive, send)
