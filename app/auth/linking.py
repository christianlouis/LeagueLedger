"""Decide which local account an OAuth/OIDC login belongs to.

Linking by e-mail address is only safe when the provider vouches for the
address. Otherwise anyone who can register ``victim@example.com`` at *some*
provider (Microsoft tenants, Facebook, a self-enrolment IdP ...) would be
logged straight into the victim's LeagueLedger account.

Rules (see ``resolve_oauth_user``):

1. A login whose provider identity (provider id + subject) is already bound
   to an account logs into that account.
2. Otherwise, if an account with the same e-mail exists, it is linked only
   when the e-mail is verified - either the provider asserts it
   (``email_verified``) or the operator lists the provider in
   ``OAUTH_TRUSTED_EMAIL_PROVIDERS`` (e.g. their own Authentik).
3. Admin accounts are never linked to a *new* provider by e-mail. An admin
   can only use the provider identity already bound to the account (or
   re-bind the same provider after the subject id was not stored, which
   still needs a verified e-mail). To add Google/Apple/... to an admin (or
   any) account, the owner signs in with an existing method and connects the
   new provider from the profile page (``link_identity``): proof of both the
   old and the new login, no e-mail matching involved.
4. Linking a verified login to an account whose e-mail was never verified
   (e.g. somebody pre-registered the address) revokes the credentials that
   were never proven - the password and other provider links - so the
   squatter loses access.
5. A new account is created when no account uses the e-mail. Its
   ``is_verified`` flag reflects what the provider asserted.
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from ..models import User

logger = logging.getLogger(__name__)


class OAuthLinkError(Exception):
    """The login cannot be attached to an account; message is user-facing."""


@dataclass
class OAuthLoginResult:
    user: User
    created: bool = False
    linked: bool = False


def trusted_email_providers() -> set:
    raw = os.getenv("OAUTH_TRUSTED_EMAIL_PROVIDERS", "")
    return {p.strip().lower() for p in raw.split(",") if p.strip()}


def email_is_verified(provider_id: str, info: Dict[str, Any]) -> bool:
    if info.get("email_verified") is True:
        return True
    return provider_id.lower() in trusted_email_providers()


def _find_by_identity(db: Session, provider_id: str, subject: str) -> Optional[User]:
    """The account bound to this provider identity, as primary or additional login.

    Additional logins live in a JSON column, so they are matched in Python. The
    user table is small (one row per player) and this runs once per login.
    """
    if not subject:
        return None
    user = (
        db.query(User)
        .filter(User.oauth_provider == provider_id, User.oauth_id == subject)
        .first()
    )
    if user is not None:
        return user
    for candidate in db.query(User).filter(User.additional_oauth_providers.isnot(None)):
        extra = candidate.additional_oauth_providers or {}
        if isinstance(extra, dict) and str(extra.get(provider_id) or "") == subject:
            return candidate
    return None


def connected_providers(user: User) -> Dict[str, str]:
    """Provider id -> ``"primary"``/``"additional"`` for the logins bound to ``user``."""
    result: Dict[str, str] = {}
    if user.oauth_provider and user.oauth_id:
        result[user.oauth_provider] = "primary"
    for provider_id, subject in (user.additional_oauth_providers or {}).items():
        if subject and provider_id not in result:
            result[provider_id] = "additional"
    return result


def link_identity(db: Session, user: User, provider_id: str, info: Dict[str, Any]) -> bool:
    """Connect a provider login to the signed-in ``user`` (profile "Connect").

    The caller has proven both logins: the session belongs to ``user`` and the
    provider just authenticated ``info``. The e-mail addresses do not have to
    match (Apple's "Hide my e-mail" relay addresses never do), and the account's
    e-mail is left unchanged. Returns False when that identity was already
    connected to this account. Commits on success; raises ``OAuthLinkError``.
    """
    subject = str(info.get("id") or "").strip()
    if not subject:
        raise OAuthLinkError("The login provider did not return an account id.")
    owner = _find_by_identity(db, provider_id, subject)
    if owner is not None:
        if owner.id == user.id:
            return False
        logger.warning(
            "Refused to connect %s identity to account %s: already bound to account %s",
            provider_id, user.id, owner.id,
        )
        raise OAuthLinkError(
            "This login is already connected to another LeagueLedger account."
        )
    current = connected_providers(user).get(provider_id)
    if current is not None:
        raise OAuthLinkError(
            "A different account of this provider is already connected. Disconnect it first."
        )
    _bind(user, provider_id, subject)
    db.commit()
    logger.info("Connected %s identity to account %s from the profile", provider_id, user.id)
    return True


def unlink_identity(db: Session, user: User, provider_id: str) -> bool:
    """Remove a login that was connected as an additional provider.

    The primary login (the one the account was created with, or the operator's
    ADMIN_OAUTH_PROVIDER) stays, so nobody locks themselves out here.
    Returns False when there was nothing to remove. Commits on success.
    """
    extra = dict(user.additional_oauth_providers or {})
    if provider_id not in extra:
        return False
    extra.pop(provider_id)
    user.additional_oauth_providers = extra or None
    db.commit()
    logger.info("Disconnected %s identity from account %s", provider_id, user.id)
    return True


def _bind(user: User, provider_id: str, subject: str) -> None:
    if not user.oauth_provider or user.oauth_provider == provider_id:
        user.oauth_provider = provider_id
        user.oauth_id = subject
    else:
        extra = dict(user.additional_oauth_providers or {})
        extra[provider_id] = subject
        user.additional_oauth_providers = extra  # reassign so the JSON change is tracked
    user.is_oauth_user = True


def _unique_username(db: Session, wanted: str) -> str:
    base = (wanted or "user").strip()[:40] or "user"
    username, counter = base, 1
    while db.query(User).filter(func.lower(User.username) == username.lower()).first():
        username = f"{base}{counter}"
        counter += 1
    return username


def _update_profile(user: User, info: Dict[str, Any]) -> None:
    if info.get("first_name") and not user.first_name:
        user.first_name = info["first_name"]
    if info.get("last_name") and not user.last_name:
        user.last_name = info["last_name"]
    if info.get("picture") and user.picture is None and not user.picture_manually_deleted:
        user.picture = info["picture"]
    user.last_login = datetime.utcnow()


def resolve_oauth_user(db: Session, provider_id: str, info: Dict[str, Any]) -> OAuthLoginResult:
    """Find, link or create the account for a normalised OAuth login.

    Commits on success. Raises ``OAuthLinkError`` when the login must be refused.
    """
    subject = str(info.get("id") or "").strip()
    email = (info.get("email") or "").strip()
    if not email:
        raise OAuthLinkError("Email address not provided by the OAuth provider")
    verified = email_is_verified(provider_id, info)

    # 1. Provider identity already bound to an account (primary or additional).
    user = _find_by_identity(db, provider_id, subject)
    if user is not None:
        if not user.is_active:
            raise OAuthLinkError("This account has been deactivated")
        _update_profile(user, info)
        db.commit()
        return OAuthLoginResult(user=user)

    existing = db.query(User).filter(func.lower(User.email) == email.lower()).first()

    # 5. Nobody uses this address yet: new account.
    if existing is None:
        user = User(
            username=_unique_username(db, info.get("name") or email.split("@")[0]),
            email=email,
            oauth_id=subject or None,
            oauth_provider=provider_id,
            is_oauth_user=True,
            first_name=info.get("first_name"),
            last_name=info.get("last_name"),
            picture=info.get("picture"),
            is_verified=verified,
            last_login=datetime.utcnow(),
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        return OAuthLoginResult(user=user, created=True)

    # 2. An account with this e-mail exists but is not bound to this identity.
    if not verified:
        logger.warning(
            "Refused OAuth login via %s for existing account %s: e-mail not verified by provider",
            provider_id, existing.id,
        )
        raise OAuthLinkError(
            "An account with this email already exists. This provider did not confirm "
            "the email address, so it cannot be linked automatically. Please log in "
            "with the method you used before."
        )
    if not existing.is_active:
        raise OAuthLinkError("This account has been deactivated")

    same_provider_rebind = existing.oauth_provider == provider_id and not existing.oauth_id
    if existing.is_admin and not same_provider_rebind:
        # 3. Never hand an admin account to a newly seen provider identity.
        logger.warning(
            "Refused to link %s identity to admin account %s by e-mail", provider_id, existing.id
        )
        raise OAuthLinkError(
            "This email belongs to an administrator account. Log in once with your "
            "existing login method, then connect this provider under Profile > "
            "Connected logins."
        )
    if existing.oauth_provider == provider_id and existing.oauth_id and existing.oauth_id != subject:
        # Same provider, different subject: a different person at that provider.
        raise OAuthLinkError(
            "This email is already linked to a different account at this provider."
        )

    if not existing.is_verified:
        # 4. The address was never proven for this account - drop the unproven
        # credentials so whoever pre-registered it cannot get back in.
        existing.hashed_password = None
        existing.oauth_provider = None
        existing.oauth_id = None
        existing.additional_oauth_providers = None
        existing.verification_token = None
        existing.reset_token = None
        existing.is_verified = True

    _bind(existing, provider_id, subject)
    _update_profile(existing, info)
    db.commit()
    logger.info("Linked %s identity to account %s (verified e-mail)", provider_id, existing.id)
    return OAuthLoginResult(user=existing, linked=True)
