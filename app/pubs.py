"""Multi-pub operation: pubs, their publicans, and pub groups (networks).

* Admins create pubs. A pub's ``name`` is its venue name on quiz nights.
* A league can belong to a pub (``League.pub_id``, its house league). The
  pub's publicans (``PubPublican``) then hold publican rights for the pub's
  nights in that league: correct every night, enter results, manage the
  venue's quizmasters and look. Technically they are handed to the existing
  permission code as grants shaped like ``VenuePublican`` rows.
* Pub groups combine several pubs into a group league. They are switched off
  until ``PUB_GROUPS_ENABLED`` is set; the tables exist either way.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime
from typing import Dict, List, Optional

from sqlalchemy.orm import Session

from .models import League, Pub, PubGroup, PubGroupMember, PubPublican, User


def pub_groups_enabled() -> bool:
    return os.getenv("PUB_GROUPS_ENABLED", "").strip().lower() in {"1", "true", "yes", "on"}


def _normalize(value: Optional[str]) -> str:
    return " ".join((value or "").split()).casefold()


@dataclass
class PubGrant:
    """A publican right derived from a pub, shaped like a ``VenuePublican`` row."""
    league_id: int
    league: League
    user_id: int
    user: User
    venue: str
    pub: Pub
    id: Optional[int] = None


def user_pubs(db: Session, user: Optional[User]) -> List[Pub]:
    if user is None:
        return []
    return (
        db.query(Pub)
        .join(PubPublican, PubPublican.pub_id == Pub.id)
        .filter(PubPublican.user_id == user.id, Pub.is_active == True)  # noqa: E712
        .order_by(Pub.name)
        .all()
    )


def pub_publican_grants(db: Session, user: Optional[User]) -> List[PubGrant]:
    """Publican rights of ``user`` for every active league run by one of their pubs."""
    grants: List[PubGrant] = []
    for pub in user_pubs(db, user):
        leagues = (
            db.query(League)
            .filter(League.pub_id == pub.id, League.is_active == True)  # noqa: E712
            .order_by(League.name)
            .all()
        )
        for league in leagues:
            grants.append(PubGrant(league_id=league.id, league=league, user_id=user.id, user=user,
                                   venue=pub.name, pub=pub))
    return grants


def is_pub_publican(db: Session, user: Optional[User]) -> bool:
    if user is None:
        return False
    return (
        db.query(PubPublican.id)
        .join(Pub, Pub.id == PubPublican.pub_id)
        .filter(PubPublican.user_id == user.id, Pub.is_active == True)  # noqa: E712
        .first()
        is not None
    )


def pub_for_venue(db: Session, venue: Optional[str]) -> Optional[Pub]:
    key = _normalize(venue)
    if not key:
        return None
    for pub in db.query(Pub).all():
        if _normalize(pub.name) == key:
            return pub
    return None


def group_standings(db: Session, group: PubGroup, cutoff: Optional[datetime] = None,
                    until: Optional[datetime] = None) -> List[dict]:
    """Group-league table: league points the teams earned in the member pubs' leagues.

    Every member pub's house leagues are evaluated for the same period. Without
    ``exchange_points`` each pub's teams stay separate rows (the table shows
    the pub next to the team); with it, teams with the same name at several member pubs are
    merged and their points added up.
    """
    from .quiz_results import league_standings  # local import: quiz_results imports this module

    pub_ids = [member.pub_id for member in group.members]
    if not pub_ids:
        return []
    leagues = (
        db.query(League)
        .filter(League.pub_id.in_(pub_ids), League.is_active == True)  # noqa: E712
        .all()
    )
    rows: Dict[str, dict] = {}
    for league in leagues:
        for row in league_standings(db, league.id, cutoff=cutoff, until=until):
            if not row["quiz_nights"]:
                continue
            pub_name = league.pub.name if league.pub else league.name
            key = _normalize(row["name"]) if group.exchange_points else f"{league.id}:{row['id']}"
            entry = rows.setdefault(key, {
                "name": row["name"], "pubs": [], "league_points": 0.0, "quiz_points": 0.0,
                "wins": 0, "quiz_nights": 0,
            })
            if pub_name not in entry["pubs"]:
                entry["pubs"].append(pub_name)
            entry["league_points"] += float(row["league_points"] or 0)
            entry["quiz_points"] += float(row["quiz_points"] or 0)
            entry["wins"] += int(row["wins"] or 0)
            entry["quiz_nights"] += int(row["quiz_nights"] or 0)
    table = sorted(rows.values(), key=lambda r: (-r["league_points"], -r["quiz_points"], -r["wins"],
                                                 r["name"].casefold()))
    previous, rank = None, 0
    for position, entry in enumerate(table, start=1):
        signature = (entry["league_points"], entry["quiz_points"], entry["wins"])
        if signature != previous:
            rank, previous = position, signature
        entry["rank"] = rank
        for field_name in ("league_points", "quiz_points"):
            value = entry[field_name]
            entry[field_name] = int(value) if float(value).is_integer() else round(value, 2)
    return table


def group_members(db: Session, group: PubGroup) -> List[Pub]:
    return (
        db.query(Pub)
        .join(PubGroupMember, PubGroupMember.pub_id == Pub.id)
        .filter(PubGroupMember.group_id == group.id)
        .order_by(Pub.name)
        .all()
    )


# --- Subscription entitlements (issue #221) ----------------------------------

PLAN_ACTIVE = "active"
PLAN_FROZEN = "frozen"


def pub_frozen(pub: Optional[Pub]) -> bool:
    """A pub whose KaufDeinQuiz subscription ended: readable, but no new nights."""
    return bool(pub is not None and pub.plan and pub.plan_status == PLAN_FROZEN)


def league_frozen(league: Optional[League]) -> bool:
    """True when ``league`` is the house league of a frozen pub."""
    return bool(league is not None and league.pub_id and pub_frozen(league.pub))


class LeagueFrozenError(ValueError):
    """Raised when a new quiz night would be created in a frozen pub's league."""
