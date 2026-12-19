#!/usr/bin/env python3
import re
from typing import Optional

from sqlalchemy.orm import Session

from .models import League, QRCode

DEFAULT_LEAGUE_NAME = "Default League"
DEFAULT_LEAGUE_SLUG = "default"


def slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or DEFAULT_LEAGUE_SLUG


def get_default_league(db: Session) -> League:
    league = db.query(League).filter(League.slug == DEFAULT_LEAGUE_SLUG).first()
    if league:
        return league

    league = db.query(League).order_by(League.id).first()
    if league:
        return league

    league = League(
        name=DEFAULT_LEAGUE_NAME,
        slug=DEFAULT_LEAGUE_SLUG,
        description="Default league for existing LeagueLedger data.",
        publisher_name="LeagueLedger",
        is_active=True,
    )
    db.add(league)
    db.commit()
    db.refresh(league)
    return league


def not_demo_league():
    """Filter: leagues of demo pubs (``Pub.is_demo``) stay out of public lists."""
    from .models import Pub
    return ~League.pub.has(Pub.is_demo == True)  # noqa: E712


def _is_empty_default(db: Session, league: League) -> bool:
    """The built-in "Default League" while nobody plays in it: no teams, no quiz nights."""
    from .models import Event, Team
    if league.slug != DEFAULT_LEAGUE_SLUG:
        return False
    return (db.query(Team.id).filter(Team.league_id == league.id).first() is None
            and db.query(Event.id).filter(Event.league_id == league.id).first() is None)


def get_active_leagues(db: Session):
    leagues = db.query(League).filter(League.is_active == True,  # noqa: E712
        League.pub_group_id.is_(None), not_demo_league()).order_by(League.name).all()
    # #325: the empty built-in league is no choice for players once a real league exists.
    real = [league for league in leagues if not _is_empty_default(db, league)]
    if real:
        return real
    if leagues:
        return leagues
    return [get_default_league(db)]


def own_league(db: Session, user_id: Optional[int], scope=None) -> Optional[League]:
    """The league the user plays in: the league of the team they joined last (#325)."""
    if not user_id:
        return None
    from .models import Team, TeamMembership
    query = (db.query(League).join(Team, Team.league_id == League.id)
             .join(TeamMembership, TeamMembership.team_id == Team.id)
             .filter(TeamMembership.user_id == user_id, League.is_active == True,  # noqa: E712
                     League.pub_group_id.is_(None)))
    if scope is not None:
        query = query.filter(League.id.in_(scope))
    return query.order_by(TeamMembership.joined_at.desc(), TeamMembership.id.desc()).first()


def parse_league_id(value) -> Optional[int]:
    try:
        return int(value) if value else None
    except (TypeError, ValueError):
        return None


def resolve_selected_league(db: Session, league_id: Optional[int]) -> League:
    if league_id:
        league = db.query(League).filter(League.id == league_id, League.is_active == True,  # noqa: E712
        League.pub_group_id.is_(None)).first()
        if league:
            return league
    return get_default_league(db)


def qr_code_league_id(qr_code: QRCode) -> Optional[int]:
    if qr_code.league_id:
        return qr_code.league_id
    if qr_code.qr_set and qr_code.qr_set.league_id:
        return qr_code.qr_set.league_id
    if qr_code.event and qr_code.event.league_id:
        return qr_code.event.league_id
    return None


def scoped_active_leagues(db: Session):
    """Public league lists: inside a pub's bubble only that pub's own leagues (app/tenant.py)."""
    from .tenant import league_ids_in_scope
    scope = league_ids_in_scope()
    if scope is None:
        return get_active_leagues(db)
    leagues = (db.query(League).filter(League.id.in_(scope), League.is_active == True)  # noqa: E712
               .order_by(League.name).all())
    return leagues or get_active_leagues(db)


def scoped_selected_league(db: Session, league_id: Optional[int], user_id: Optional[int] = None) -> League:
    """The league a public page shows: inside a bubble never another pub's league.

    Without a (valid) choice: the league the user plays in (#325), then the
    pub's house league; outside a bubble the first league players can choose,
    so nobody starts in the empty built-in league.
    """
    from .tenant import league_ids_in_scope
    scope = league_ids_in_scope()
    if scope is None:
        if league_id:
            return resolve_selected_league(db, league_id)
        own = own_league(db, user_id)
        if own is not None:
            return own
        default = get_default_league(db)
        if _is_empty_default(db, default):
            return get_active_leagues(db)[0]
        return default
    if league_id in scope:
        return resolve_selected_league(db, league_id)
    own = own_league(db, user_id, scope)
    if own is not None:
        return own
    first = min(scope)
    return resolve_selected_league(db, first)
