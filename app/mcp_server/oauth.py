"""OAuth 2.1 authorization server for the MCP endpoint (#178, #281).

LeagueLedger issues its own tokens for ``/mcp``; the MCP SDK provides the
protocol endpoints (metadata, DCR, authorize, token, revoke) and calls this
provider. The user signs in with their normal LeagueLedger login (password,
Google, Apple, Authentik) and approves the client on ``/mcp/consent``.

Storage rules:
* codes, access and refresh tokens: only SHA-256 hashes in the database;
* client secrets: not stored at all, derived as HMAC(SECRET_KEY, client_id);
* one ``McpOAuthGrant`` row per connection, refresh rotates both tokens in
  place with a compare-and-swap on the old refresh hash, so two concurrent
  refreshes cannot both succeed;
* a deactivated or deleted user loses every token at once (checked on every
  request, rows removed by ``forget_user``).

Effective rights are never stored in the token: every tool call checks the
user's current roles (admin, quizmaster, publican) plus the token scopes.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional
from urllib.parse import urlencode

from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from sqlalchemy import update
from sqlalchemy.orm import Session

from ..models import McpOAuthClient, McpOAuthCode, McpOAuthGrant, User

logger = logging.getLogger(__name__)

SCOPE_READ = "read"
SCOPE_WRITE = "write"
SCOPES = [SCOPE_READ, SCOPE_WRITE]

ACCESS_TOKEN_TTL = timedelta(hours=1)
REFRESH_TOKEN_TTL = timedelta(days=30)
CODE_TTL = timedelta(minutes=5)
# A pending authorization request (signed, in the consent URL) is valid this long.
CONSENT_TTL_SECONDS = 15 * 60
# Registered clients nobody ever approved are removed after this time.
UNUSED_CLIENT_TTL = timedelta(days=7)
# Hard cap so open registration cannot fill the table.
MAX_CLIENTS = 2000
MAX_REDIRECT_URIS = 10
MAX_METADATA_BYTES = 8000

CONSENT_PATH = "/mcp/consent"
_CONSENT_SALT = "leagueledger.mcp.consent"
_SECRET_SALT = b"leagueledger.mcp.client-secret:"


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def token_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _epoch(value: datetime) -> int:
    return int(value.replace(tzinfo=timezone.utc).timestamp())


def scope_string(scopes) -> str:
    """Known scopes only, in a fixed order."""
    wanted = set(scopes or [])
    return " ".join(scope for scope in SCOPES if scope in wanted)


def forget_user(db: Session, user_id: int) -> None:
    """Remove every MCP code and connection of a user (account deletion)."""
    db.query(McpOAuthCode).filter(McpOAuthCode.user_id == user_id).delete(synchronize_session=False)
    db.query(McpOAuthGrant).filter(McpOAuthGrant.user_id == user_id).delete(synchronize_session=False)


def user_grants(db: Session, user_id: int) -> list:
    """The user's connections with the client name, newest first."""
    rows = (db.query(McpOAuthGrant, McpOAuthClient.client_name)
            .outerjoin(McpOAuthClient, McpOAuthClient.client_id == McpOAuthGrant.client_id)
            .filter(McpOAuthGrant.user_id == user_id)
            .order_by(McpOAuthGrant.created_at.desc(), McpOAuthGrant.id.desc())
            .all())
    return [{"grant": grant, "client_name": name or grant.client_id} for grant, name in rows]


def revoke_user_grant(db: Session, user_id: int, grant_id: int) -> bool:
    """Disconnect one of the user's own connections; False if it is not theirs."""
    deleted = (db.query(McpOAuthGrant)
               .filter(McpOAuthGrant.id == grant_id, McpOAuthGrant.user_id == user_id)
               .delete(synchronize_session=False))
    return bool(deleted)


def cleanup(db: Session, now: Optional[datetime] = None) -> None:
    """Drop expired codes, dead grants and clients nobody approved."""
    now = now or utcnow()
    db.query(McpOAuthCode).filter(McpOAuthCode.expires_at < now - timedelta(hours=1)).delete(synchronize_session=False)
    db.query(McpOAuthGrant).filter(McpOAuthGrant.refresh_expires_at < now).delete(synchronize_session=False)
    db.query(McpOAuthClient).filter(
        McpOAuthClient.last_used_at.is_(None),
        McpOAuthClient.created_at < now - UNUSED_CLIENT_TTL,
    ).delete(synchronize_session=False)


class LeagueLedgerOAuthProvider:
    """``OAuthAuthorizationServerProvider`` backed by the LeagueLedger database."""

    def __init__(self, session_factory: Callable[[], Session], secret_key: str, base_url: str,
                 trusted_origins: Optional[list] = None):
        self.session_factory = session_factory
        self.secret_key = secret_key
        self.base_url = base_url.rstrip("/")
        # RFC 8707 resource indicators we accept: /mcp on the base URL and on
        # every trusted origin (www., apex) - they all serve the same endpoint.
        self.resources = {f"{origin.rstrip('/')}/mcp".lower()
                          for origin in [self.base_url, *(trusted_origins or [])] if origin}
        self.serializer = URLSafeTimedSerializer(secret_key, salt=_CONSENT_SALT)

    # ------------------------------------------------------------------ clients
    def client_secret(self, client_id: str) -> str:
        return hmac.new(self.secret_key.encode("utf-8"), _SECRET_SALT + client_id.encode("utf-8"),
                        hashlib.sha256).hexdigest()

    async def get_client(self, client_id: str) -> Optional[OAuthClientInformationFull]:
        if not client_id or len(client_id) > 64:
            return None
        with self.session_factory() as db:
            row = db.query(McpOAuthClient).filter(McpOAuthClient.client_id == client_id).first()
            if row is None:
                return None
            info = OAuthClientInformationFull.model_validate({**row.client_metadata, "client_id": row.client_id})
        if info.token_endpoint_auth_method and info.token_endpoint_auth_method != "none":
            info.client_secret = self.client_secret(info.client_id)
        return info

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        uris = client_info.redirect_uris or []
        if not uris or len(uris) > MAX_REDIRECT_URIS:
            raise RegistrationError("invalid_redirect_uri", f"1 to {MAX_REDIRECT_URIS} redirect_uris required")
        for uri in uris:
            scheme = (uri.scheme or "").lower()
            host = (uri.host or "").lower()
            if scheme == "https" or (scheme == "http" and host in ("localhost", "127.0.0.1", "[::1]", "::1")):
                continue
            raise RegistrationError("invalid_redirect_uri", "redirect_uris must use https (http only for localhost)")
        # The secret the SDK minted is replaced by the derived one, so it never
        # has to be stored; the response to the client carries this value.
        if client_info.token_endpoint_auth_method and client_info.token_endpoint_auth_method != "none":
            client_info.client_secret = self.client_secret(client_info.client_id)
        stored = client_info.model_dump(mode="json", exclude={"client_secret", "client_id"}, exclude_none=True)
        if len(str(stored)) > MAX_METADATA_BYTES:
            raise RegistrationError("invalid_client_metadata", "client metadata too large")
        with self.session_factory() as db:
            cleanup(db)
            if db.query(McpOAuthClient).count() >= MAX_CLIENTS:
                logger.warning("MCP client registration refused: %s clients registered", MAX_CLIENTS)
                raise RegistrationError("invalid_client_metadata", "registration temporarily unavailable")
            db.add(McpOAuthClient(client_id=client_info.client_id,
                                  client_name=(client_info.client_name or "")[:200] or None,
                                  client_metadata=stored))
            db.commit()

    # ---------------------------------------------------------------- authorize
    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        """Send the browser to the consent page with the request signed into the URL."""
        scopes = scope_string(params.scopes or SCOPES)
        if not scopes:
            raise AuthorizeError("invalid_scope", "no supported scope requested")
        resource = params.resource
        if resource and resource.rstrip("/").lower() not in self.resources:
            raise AuthorizeError("invalid_request", "unknown resource")
        request = {
            "c": client.client_id,
            "r": str(params.redirect_uri),
            "e": bool(params.redirect_uri_provided_explicitly),
            "s": params.state,
            "p": params.code_challenge,
            "sc": scopes,
            "rs": resource,
        }
        return f"{self.base_url}{CONSENT_PATH}?{urlencode({'req': self.serializer.dumps(request)})}"

    def load_consent_request(self, token: str) -> Optional[dict]:
        """The pending request from a consent URL, or None if forged/expired."""
        try:
            data = self.serializer.loads(token, max_age=CONSENT_TTL_SECONDS)
        except (BadSignature, SignatureExpired):
            return None
        return data if isinstance(data, dict) and data.get("c") and data.get("r") and data.get("p") else None

    def approve(self, db: Session, user: User, request: dict) -> str:
        """Create a code for ``user`` and return the client's redirect URL (no commit)."""
        code = secrets.token_urlsafe(32)
        db.add(McpOAuthCode(
            code_hash=token_hash(code), client_id=request["c"], user_id=user.id,
            redirect_uri=request["r"], redirect_uri_explicit=bool(request.get("e")),
            code_challenge=request["p"], scopes=request["sc"], resource=request.get("rs"),
            expires_at=utcnow() + CODE_TTL,
        ))
        db.query(McpOAuthClient).filter(McpOAuthClient.client_id == request["c"]).update(
            {"last_used_at": utcnow()}, synchronize_session=False)
        return construct_redirect_uri(request["r"], code=code, state=request.get("s"))

    @staticmethod
    def deny_url(request: dict) -> str:
        return construct_redirect_uri(request["r"], error="access_denied", state=request.get("s"))

    # -------------------------------------------------------------------- codes
    async def load_authorization_code(self, client: OAuthClientInformationFull,
                                      authorization_code: str) -> Optional[AuthorizationCode]:
        with self.session_factory() as db:
            row = (db.query(McpOAuthCode)
                   .filter(McpOAuthCode.code_hash == token_hash(authorization_code),
                           McpOAuthCode.client_id == client.client_id,
                           McpOAuthCode.used_at.is_(None))
                   .first())
            if row is None:
                return None
            return AuthorizationCode(
                code=authorization_code, scopes=row.scopes.split(), expires_at=_epoch(row.expires_at),
                client_id=row.client_id, code_challenge=row.code_challenge, redirect_uri=row.redirect_uri,
                redirect_uri_provided_explicitly=row.redirect_uri_explicit, resource=row.resource,
                subject=str(row.user_id),
            )

    async def exchange_authorization_code(self, client: OAuthClientInformationFull,
                                          authorization_code: AuthorizationCode) -> OAuthToken:
        now = utcnow()
        with self.session_factory() as db:
            # Use the code exactly once, also under concurrent requests.
            used = db.execute(
                update(McpOAuthCode)
                .where(McpOAuthCode.code_hash == token_hash(authorization_code.code),
                       McpOAuthCode.client_id == client.client_id,
                       McpOAuthCode.used_at.is_(None))
                .values(used_at=now)
            ).rowcount
            if used != 1:
                db.rollback()
                raise TokenError("invalid_grant", "authorization code already used")
            user = db.get(User, int(authorization_code.subject or 0))
            if user is None or user.is_active is False:
                db.rollback()
                raise TokenError("invalid_grant", "account not active")
            access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            db.add(McpOAuthGrant(
                client_id=client.client_id, user_id=user.id,
                scopes=scope_string(authorization_code.scopes), resource=authorization_code.resource,
                access_hash=token_hash(access), access_expires_at=now + ACCESS_TOKEN_TTL,
                refresh_hash=token_hash(refresh), refresh_expires_at=now + REFRESH_TOKEN_TTL,
            ))
            db.commit()
        return OAuthToken(access_token=access, token_type="Bearer",
                          expires_in=int(ACCESS_TOKEN_TTL.total_seconds()),
                          scope=scope_string(authorization_code.scopes), refresh_token=refresh)

    # ------------------------------------------------------------------- tokens
    async def load_refresh_token(self, client: OAuthClientInformationFull,
                                 refresh_token: str) -> Optional[RefreshToken]:
        with self.session_factory() as db:
            grant = (db.query(McpOAuthGrant)
                     .filter(McpOAuthGrant.refresh_hash == token_hash(refresh_token),
                             McpOAuthGrant.client_id == client.client_id)
                     .first())
            if grant is None or grant.refresh_expires_at < utcnow():
                return None
            return RefreshToken(token=refresh_token, client_id=grant.client_id, scopes=grant.scopes.split(),
                                expires_at=_epoch(grant.refresh_expires_at), resource=grant.resource,
                                subject=str(grant.user_id))

    async def exchange_refresh_token(self, client: OAuthClientInformationFull,
                                     refresh_token: RefreshToken, scopes: list) -> OAuthToken:
        now = utcnow()
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        granted = scope_string(scopes) or scope_string(refresh_token.scopes)
        with self.session_factory() as db:
            user = db.get(User, int(refresh_token.subject or 0))
            if user is None or user.is_active is False:
                raise TokenError("invalid_grant", "account not active")
            # Compare-and-swap on the old refresh hash: only one refresh wins.
            swapped = db.execute(
                update(McpOAuthGrant)
                .where(McpOAuthGrant.refresh_hash == token_hash(refresh_token.token),
                       McpOAuthGrant.client_id == client.client_id)
                .values(access_hash=token_hash(access), access_expires_at=now + ACCESS_TOKEN_TTL,
                        refresh_hash=token_hash(refresh), refresh_expires_at=now + REFRESH_TOKEN_TTL,
                        scopes=granted)
            ).rowcount
            if swapped != 1:
                db.rollback()
                raise TokenError("invalid_grant", "refresh token already used")
            db.commit()
        return OAuthToken(access_token=access, token_type="Bearer",
                          expires_in=int(ACCESS_TOKEN_TTL.total_seconds()), scope=granted,
                          refresh_token=refresh)

    async def load_access_token(self, token: str) -> Optional[AccessToken]:
        if not token or len(token) > 200:
            return None
        now = utcnow()
        with self.session_factory() as db:
            row = (db.query(McpOAuthGrant, User)
                   .join(User, User.id == McpOAuthGrant.user_id)
                   .filter(McpOAuthGrant.access_hash == token_hash(token))
                   .first())
            if row is None:
                return None
            grant, user = row
            if grant.access_expires_at < now or user.is_active is False:
                return None
            # Touch at most once a minute: fewer writes on busy connections.
            if grant.last_used_at is None or grant.last_used_at < now - timedelta(minutes=1):
                grant.last_used_at = now
                db.commit()
            return AccessToken(token=token, client_id=grant.client_id, scopes=grant.scopes.split(),
                               expires_at=_epoch(grant.access_expires_at), resource=grant.resource,
                               subject=str(grant.user_id))

    async def revoke_token(self, token) -> None:
        """Revoking either token ends the whole connection (access + refresh)."""
        digest = token_hash(token.token)
        with self.session_factory() as db:
            db.query(McpOAuthGrant).filter(
                McpOAuthGrant.client_id == token.client_id,
                (McpOAuthGrant.access_hash == digest) | (McpOAuthGrant.refresh_hash == digest),
            ).delete(synchronize_session=False)
            db.commit()

    async def exchange_identity_assertion(self, client, params):  # pragma: no cover - not enabled
        raise TokenError("unsupported_grant_type", "identity assertion grant is not supported")
