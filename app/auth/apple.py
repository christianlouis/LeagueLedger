"""Sign in with Apple.

Apple differs from the other OAuth providers in four ways:

* The client secret is not a static string but a short-lived ES256 JWT that we
  sign with the private key (.p8) from the Apple Developer account.
* When the ``name``/``email`` scopes are requested Apple sends the callback as a
  cross-site ``form_post``. The ``SameSite=Lax`` session cookie is not sent with
  that POST, so the POST handler (``views/auth.py``) wraps the form fields into
  an encrypted, short-lived token and redirects to the normal GET callback,
  where the session (state, nonce) is available again. See ``seal_callback``.
* User data comes from the ID token, not from a userinfo endpoint. We verify the
  token's signature against Apple's JWKS, issuer, audience, expiry and nonce.
* The user's name is only sent once, on the very first authorisation, as a
  JSON form field (``user``). It is never part of the ID token.

Required environment (all four, otherwise the button is hidden):

    APPLE_CLIENT_ID    Services ID, e.g. net.leagueledger.signin
    APPLE_TEAM_ID      10-character Team ID of the developer account
    APPLE_KEY_ID       Key ID of the "Sign in with Apple" key
    APPLE_PRIVATE_KEY  Contents of AuthKey_<KEYID>.p8 (PEM; literal "\\n" allowed)
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import secrets
import time
from typing import Any, Dict, Optional
from urllib.parse import urlencode

import httpx
import jwt
from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException, Request
from jwt import PyJWKClient

from .provider_base import OAuthProvider, claim_is_true

logger = logging.getLogger(__name__)

APPLE_ISSUER = "https://appleid.apple.com"
APPLE_AUTHORIZE_URL = "https://appleid.apple.com/auth/authorize"
APPLE_TOKEN_URL = "https://appleid.apple.com/auth/token"
APPLE_JWKS_URL = "https://appleid.apple.com/auth/keys"

NONCE_SESSION_KEY = "apple_oauth_nonce"
# The sealed POST payload only has to survive one redirect.
CALLBACK_TOKEN_TTL_SECONDS = 300
# Apple allows up to six months; a few minutes is plenty for one code exchange.
CLIENT_SECRET_TTL_SECONDS = 300


def _load_private_key(raw: str) -> str:
    key = (raw or "").strip().strip('"')
    if "\\n" in key and "\n" not in key:
        key = key.replace("\\n", "\n")
    return key


class AppleOAuth(OAuthProvider):
    provider_id = "apple"
    display_name = "Apple"
    icon_class = "fab fa-apple"
    button_color = "#000000"

    def __init__(self):
        self.client_id = os.getenv("APPLE_CLIENT_ID", "").strip()
        self.team_id = os.getenv("APPLE_TEAM_ID", "").strip()
        self.key_id = os.getenv("APPLE_KEY_ID", "").strip()
        self.private_key = _load_private_key(os.getenv("APPLE_PRIVATE_KEY", ""))
        self._jwks_client: Optional[PyJWKClient] = None
        super().__init__()

    # ``client`` is only a marker here: OAuthManager lists providers whose
    # client is not None. We talk to Apple with plain httpx.
    def initialize_client(self):
        if not all([self.client_id, self.team_id, self.key_id, self.private_key]):
            self.client = None
            return
        try:
            self.client_secret()  # fail early on a broken key
        except Exception as exc:  # noqa: BLE001 - any key problem disables the button
            logger.error("Sign in with Apple disabled: private key unusable (%s)", type(exc).__name__)
            self.client = None
            return
        self.client = True

    def client_secret(self, now: Optional[int] = None) -> str:
        issued = int(now if now is not None else time.time())
        return jwt.encode(
            {
                "iss": self.team_id,
                "iat": issued,
                "exp": issued + CLIENT_SECRET_TTL_SECONDS,
                "aud": APPLE_ISSUER,
                "sub": self.client_id,
            },
            self.private_key,
            algorithm="ES256",
            headers={"kid": self.key_id},
        )

    async def get_login_url(self, request: Request, redirect_uri: str) -> str:
        if not self.client:
            raise HTTPException(status_code=500, detail="Sign in with Apple is not configured")
        nonce = secrets.token_urlsafe(24)
        request.session[NONCE_SESSION_KEY] = nonce
        params = {
            "client_id": self.client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "response_mode": "form_post",
            "scope": "name email",
            "state": str(request.session.get("session_id", "")),
            "nonce": nonce,
        }
        return f"{APPLE_AUTHORIZE_URL}?{urlencode(params)}"

    async def get_user_info(self, request: Request, redirect_uri: str, code: str) -> Dict[str, Any]:
        if not self.client:
            raise HTTPException(status_code=500, detail="Sign in with Apple is not configured")
        expected_nonce = request.session.pop(NONCE_SESSION_KEY, None)
        if not expected_nonce:
            raise HTTPException(status_code=400, detail="Apple login expired, please try again")

        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.post(
                APPLE_TOKEN_URL,
                data={
                    "client_id": self.client_id,
                    "client_secret": self.client_secret(),
                    "code": code,
                    "grant_type": "authorization_code",
                    "redirect_uri": redirect_uri,
                },
                headers={"Accept": "application/json"},
            )
        if response.status_code != 200:
            # Apple answers {"error": "invalid_grant"} etc.; never log the code.
            error = ""
            try:
                error = str(response.json().get("error", ""))[:60]
            except ValueError:
                pass
            logger.warning("Apple token exchange failed: HTTP %s %s", response.status_code, error)
            raise HTTPException(status_code=400, detail="Apple login failed")

        id_token = response.json().get("id_token")
        if not id_token:
            raise HTTPException(status_code=400, detail="Apple sent no ID token")
        # PyJWKClient fetches Apple's keys synchronously; keep the event loop free.
        claims = await asyncio.to_thread(self.verify_id_token, id_token, expected_nonce)

        # The name only arrives on the first authorisation, via the sealed POST.
        profile = getattr(request.state, "apple_user", None) or {}
        claims["_apple_name"] = profile.get("name") or {}
        return claims

    def _jwks(self) -> PyJWKClient:
        if self._jwks_client is None:
            self._jwks_client = PyJWKClient(APPLE_JWKS_URL, cache_keys=True)
        return self._jwks_client

    def verify_id_token(self, id_token: str, expected_nonce: str, signing_key: Any = None) -> Dict[str, Any]:
        try:
            key = signing_key or self._jwks().get_signing_key_from_jwt(id_token).key
            claims = jwt.decode(
                id_token,
                key,
                algorithms=["RS256"],
                audience=self.client_id,
                issuer=APPLE_ISSUER,
                options={"require": ["exp", "iat", "sub", "aud", "iss"]},
                leeway=60,
            )
        except jwt.PyJWTError as exc:
            logger.warning("Apple ID token rejected: %s", type(exc).__name__)
            raise HTTPException(status_code=400, detail="Apple login failed: invalid ID token") from None
        if not secrets.compare_digest(str(claims.get("nonce") or ""), expected_nonce):
            raise HTTPException(status_code=400, detail="Apple login failed: nonce mismatch")
        return claims

    def get_normalized_user_data(self, user_info: Dict[str, Any]) -> Dict[str, Any]:
        name = user_info.get("_apple_name") or {}
        first = (name.get("firstName") or "").strip()[:100] or None
        last = (name.get("lastName") or "").strip()[:100] or None
        email = user_info.get("email")
        full = " ".join(p for p in (first, last) if p)
        raw = {k: v for k, v in user_info.items() if not k.startswith("_")}
        return {
            "id": str(user_info.get("sub") or ""),
            "email": email,
            # Without a name (repeat logins, hidden name) the username is built
            # from the e-mail; for relay addresses that is a random handle,
            # which keeps the real identity private. Users can rename later.
            "name": full or None,
            "first_name": first,
            "last_name": last,
            "picture": None,
            # Apple only hands out addresses it has verified, including
            # privaterelay.appleid.com relay addresses. The claim is not
            # always present in the ID token, so only an explicit "false"
            # (possible for managed/business Apple IDs) counts as unverified.
            "email_verified": apple_email_verified(user_info),
            "raw": raw,
        }


def apple_email_verified(claims: Dict[str, Any]) -> bool:
    """Return whether Apple vouches for the e-mail in ``claims``."""
    if not claims.get("email"):
        return False
    value = claims.get("email_verified")
    logger.info(
        "Apple ID token: email_verified=%r (%s), is_private_email=%r",
        value, type(value).__name__, claims.get("is_private_email"),
    )
    if value is None:
        return True
    if isinstance(value, str) and value.strip().lower() == "false":
        return False
    if value is False:
        return False
    return claim_is_true(value)


# --- sealing the cross-site form_post -------------------------------------

def _fernet(secret_key: str) -> Fernet:
    digest = hashlib.sha256(b"leagueledger-apple-callback:" + secret_key.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def seal_callback(secret_key: str, form: Dict[str, Any]) -> str:
    """Encrypt the Apple POST fields so they can travel in a redirect URL.

    Encrypted (not just signed) so that neither the authorisation code nor the
    user's name ends up readable in proxy or ingress access logs.
    """
    user: Dict[str, Any] = {}
    raw_user = form.get("user")
    if raw_user:
        try:
            parsed = json.loads(str(raw_user)[:2000])
            if isinstance(parsed, dict) and isinstance(parsed.get("name"), dict):
                user = {"name": {k: str(v)[:100] for k, v in parsed["name"].items()
                                 if k in ("firstName", "lastName")}}
        except ValueError:
            user = {}
    payload = {
        "code": str(form.get("code") or "")[:2000],
        "state": str(form.get("state") or "")[:200],
        "error": str(form.get("error") or "")[:100],
        "user": user,
    }
    return _fernet(secret_key).encrypt(json.dumps(payload).encode()).decode()


def open_callback(secret_key: str, token: str) -> Optional[Dict[str, Any]]:
    try:
        data = _fernet(secret_key).decrypt(token.encode(), ttl=CALLBACK_TOKEN_TTL_SECONDS)
    except (InvalidToken, ValueError):
        return None
    try:
        payload = json.loads(data)
    except ValueError:
        return None
    return payload if isinstance(payload, dict) else None
