"""Pub subscription entitlements from KaufDeinQuiz (issue #221).

A KaufDeinQuiz Pub-Abo includes LeagueLedger. When the shop approves a pub's
subscription it sends a signed entitlement; LeagueLedger then creates the pub
and its house league (or updates the existing one). When the subscription
ends, the shop sends ``status: frozen``: everything stays readable, but no new
quiz nights can be created in the pub's league. Nothing is ever deleted.

Contract: docs/integrations/entitlements.md
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import List, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from .league_context import slugify
from .models import League, Pub
from .pubs import PLAN_ACTIVE, PLAN_FROZEN
from .quiz_results import configured_secrets as results_secrets

logger = logging.getLogger(__name__)

SECRET_ENV = "LEAGUELEDGER_ENTITLEMENTS_SECRET"
PLAN_SUBSCRIPTION = "subscription"
STATUSES = (PLAN_ACTIVE, PLAN_FROZEN)
LEAGUE_SUFFIX = " Quiz-Liga"
# KDQ house standard (Christian 2026-12-17, "KISS"): only the top 5 teams of a night score.
HOUSE_PLACEMENT_POINTS = [25, 20, 15, 10, 5, 0]


def configured_secrets() -> List[str]:
    """Secrets for entitlement webhooks; falls back to the results webhook secret."""
    raw = os.getenv(SECRET_ENV, "")
    own = [secret.strip() for secret in raw.split(",") if secret.strip()]
    return own or results_secrets()


class EntitlementConflict(ValueError):
    """The pub name is taken by a pub that is not bound to this subscription."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass
class EntitlementResult:
    state: str  # created | updated | duplicate | stale
    pub: Optional[Pub]
    league: Optional[League]


def _naive_utc(value: datetime) -> datetime:
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc)
    return value.replace(tzinfo=None)


def _unique(db: Session, model, column, wanted: str, limit: int) -> str:
    """``wanted`` or ``wanted-2``/``wanted 2`` … so that ``column`` stays unique."""
    candidate = wanted[:limit]
    counter = 2
    while db.query(model.id).filter(func.lower(column) == candidate.casefold()).first() is not None:
        suffix = f"-{counter}" if column.key == "slug" else f" {counter}"
        candidate = wanted[: limit - len(suffix)] + suffix
        counter += 1
    return candidate


def house_league(pub: Pub) -> Optional[League]:
    leagues = sorted(pub.leagues, key=lambda league: league.id)
    return leagues[0] if leagues else None


def _clean(value: Optional[str], limit: int) -> Optional[str]:
    text = " ".join((value or "").split())[:limit]
    return text or None


def _clean_website(value: Optional[str]) -> Optional[str]:
    text = _clean(value, 255)
    if text and text.startswith(("https://", "http://")):
        return text
    return None


def apply_entitlement(db: Session, *, event_id: str, subscription_ref: str, status: str,
                      pub_name: str, city: Optional[str], website: Optional[str],
                      issued_at: datetime) -> EntitlementResult:
    """Create or update the pub for ``subscription_ref`` (caller commits).

    Raises :class:`EntitlementConflict` when the name belongs to another pub.
    """
    issued_at = _naive_utc(issued_at)
    pub = db.query(Pub).filter(Pub.subscription_ref == subscription_ref).first()
    if pub is not None:
        if pub.entitlement_event_id == event_id:
            return EntitlementResult("duplicate", pub, house_league(pub))
        if pub.entitlement_issued_at and issued_at < pub.entitlement_issued_at:
            return EntitlementResult("stale", pub, house_league(pub))
        pub.plan = PLAN_SUBSCRIPTION
        pub.plan_status = status
        pub.entitlement_issued_at = issued_at
        pub.entitlement_event_id = event_id
        # Name and slug stay: the name is the venue of the pub's quiz nights.
        pub.city = _clean(city, 100) or pub.city
        pub.website = _clean_website(website) or pub.website
        league = house_league(pub)
        if league is None and status == PLAN_ACTIVE:
            league = _create_house_league(db, pub)
        return EntitlementResult("updated", pub, league)

    if status == PLAN_FROZEN:
        # Nothing to pause: the subscription never reached LeagueLedger.
        return EntitlementResult("stale", None, None)
    name = _clean(pub_name, 200)
    if not name or len(name) < 2:
        raise ValueError("pub name missing")
    if db.query(Pub.id).filter(func.lower(Pub.name) == name.casefold()).first() is not None:
        # An admin links an existing pub on /admin/pubs/<id> (subscription field).
        raise EntitlementConflict("pub_name_taken")
    pub = Pub(
        name=name,
        slug=_unique(db, Pub, Pub.slug, slugify(name)[:120].strip("-") or "pub", 120),
        city=_clean(city, 100),
        website=_clean_website(website),
        is_active=True,
        plan=PLAN_SUBSCRIPTION,
        plan_status=status,
        subscription_ref=subscription_ref,
        entitlement_issued_at=issued_at,
        entitlement_event_id=event_id,
    )
    db.add(pub)
    db.flush()
    league = _create_house_league(db, pub)
    return EntitlementResult("created", pub, league)


def _create_house_league(db: Session, pub: Pub) -> League:
    name = _unique(db, League, League.name, (pub.name[: 100 - len(LEAGUE_SUFFIX)] + LEAGUE_SUFFIX), 100)
    slug = _unique(db, League, League.slug, pub.slug, 120)
    league = League(name=name, slug=slug, publisher_name=pub.name[:100], is_active=True, pub_id=pub.id,
                    placement_points=list(HOUSE_PLACEMENT_POINTS))
    db.add(league)
    db.flush()
    logger.info("Created house league %s for subscribed pub %s", league.slug, pub.slug)
    return league


def system_inviter(db: Session):
    """The account that sends automatic invitations: the first active admin."""
    from .models import User
    return (db.query(User).filter(User.is_admin.is_(True), User.is_active.isnot(False))
            .order_by(User.id).first())


def invite_publican(db: Session, pub: Pub, email: Optional[str], language: Optional[str] = None):
    """Invite the subscriber as the pub's publican (#335), once.

    Nothing happens when the pub already has a publican or an open publican
    invitation, when no address came along, or when there is no admin to send it.
    Returns the SentInvitation (caller commits, then mails) or None.
    """
    from . import invitations as inv
    from .models import Invitation, PubPublican
    if not email or pub is None or pub.plan_status != PLAN_ACTIVE:
        return None
    if db.query(PubPublican.id).filter(PubPublican.pub_id == pub.id).first() is not None:
        return None
    if db.query(Invitation.id).filter(Invitation.pub_id == pub.id, Invitation.role == inv.ROLE_PUB_PUBLICAN,
                                      Invitation.accepted_at.is_(None), Invitation.revoked_at.is_(None)).first():
        return None
    inviter = system_inviter(db)
    if inviter is None:
        logger.warning("No admin account to invite the publican of pub %s", pub.slug)
        return None
    try:
        return inv.invite(db, inviter, email, inv.ROLE_PUB_PUBLICAN, pub_id=pub.id, language=language)
    except inv.InvitationError as exc:
        logger.warning("Publican invitation for pub %s not sent: %s", pub.slug, exc)
        return None


__all__ = [
    "HOUSE_PLACEMENT_POINTS",
    "invite_publican",
    "EntitlementConflict",
    "EntitlementResult",
    "PLAN_SUBSCRIPTION",
    "SECRET_ENV",
    "STATUSES",
    "apply_entitlement",
    "configured_secrets",
    "house_league",
]
