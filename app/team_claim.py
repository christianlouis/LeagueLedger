"""Pick a team at the pub table: one of yours, an unclaimed one, or a new one.

Used by the QR claim page (``/redeem``) and the player check-in (``/checkin``),
so a team can register itself the moment it scans its first code. Teams that
the quizmaster created by typing results have no members yet; the first player
who claims such a team becomes its captain.
"""
from __future__ import annotations

from typing import List, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from .models import Team, TeamMembership, User

TEAM_NAME_MAX = 100


class TeamChoiceError(ValueError):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def user_teams(db: Session, user: User, league_id: int) -> List[Team]:
    return (
        db.query(Team)
        .join(TeamMembership, Team.id == TeamMembership.team_id)
        .filter(TeamMembership.user_id == user.id, Team.league_id == league_id)
        .order_by(Team.name)
        .all()
    )


def claimable_teams(db: Session, league_id: int, exclude_ids=()) -> List[Team]:
    """Active teams of the league that nobody has registered yet."""
    has_member = db.query(TeamMembership.id).filter(TeamMembership.team_id == Team.id).exists()
    query = db.query(Team).filter(Team.league_id == league_id, Team.is_active != False, ~has_member)  # noqa: E712
    if exclude_ids:
        query = query.filter(~Team.id.in_(list(exclude_ids)))
    return query.order_by(Team.name).all()


def _is_claimable(db: Session, team: Team) -> bool:
    """True if the team has no members yet, checked under a row lock.

    Two players can scan at the same table at the same moment. Locking the
    team row (``SELECT ... FOR UPDATE``) serialises their claims, and the
    membership check is a locking read too, so on MySQL (REPEATABLE READ) the
    second claimer sees the first one's committed membership instead of an
    old snapshot and joins (or is refused) instead of becoming a second captain.
    SQLite ignores FOR UPDATE but serialises writers anyway.
    """
    db.query(Team.id).filter(Team.id == team.id).with_for_update().first()
    return (
        db.query(TeamMembership.id)
        .filter(TeamMembership.team_id == team.id)
        .with_for_update()
        .first()
        is None
    )


def _make_captain(db: Session, user: User, team: Team) -> None:
    db.add(TeamMembership(user_id=user.id, team_id=team.id, is_admin=True, is_captain=True))
    if team.owner_id is None:
        team.owner_id = user.id
    team.is_public = True
    db.flush()


def resolve_team_choice(db: Session, user: User, league_id: int, team_id: Optional[str],
                        new_team_name: Optional[str]) -> Team:
    """Return the chosen team, registering or creating it if needed (caller commits)."""
    name = " ".join((new_team_name or "").split())[:TEAM_NAME_MAX]
    if name:
        existing = (
            db.query(Team)
            .filter(Team.league_id == league_id, func.lower(Team.name) == name.casefold())
            .first()
        )
        if existing is None:
            from .team_merge import find_by_alias

            # Old spelling of a merged team or the same name written differently:
            # pick the existing team (membership checks below) instead of a new one.
            existing = find_by_alias(db, league_id, name)
        if existing is not None:
            team_id = str(existing.id)
        else:
            if len(name) < 2:
                raise TeamChoiceError("The team name is too short.")
            team = Team(name=name, league_id=league_id, is_active=True, is_public=True, owner_id=user.id)
            db.add(team)
            db.flush()
            _make_captain(db, user, team)
            return team
    try:
        chosen_id = int(team_id or 0)
    except (TypeError, ValueError):
        chosen_id = 0
    if chosen_id <= 0:
        raise TeamChoiceError("Please pick your team or type a new team name.")
    team = db.query(Team).filter(Team.id == chosen_id, Team.league_id == league_id).first()
    if team is None:
        raise TeamChoiceError("The selected team could not be found in this league.")
    is_member = db.query(TeamMembership.id).filter(
        TeamMembership.user_id == user.id, TeamMembership.team_id == team.id
    ).first() is not None
    if is_member:
        return team
    if _is_claimable(db, team):
        _make_captain(db, user, team)
        return team
    if team.is_open:
        db.add(TeamMembership(user_id=user.id, team_id=team.id))
        db.flush()
        return team
    raise TeamChoiceError(
        f"Team “{team.name}” is already registered. Ask its captain to add you, "
        "or send a join request from the team page."
    )
