"""Helper functions for team views and actions"""
from datetime import datetime

from sqlalchemy import func
from sqlalchemy.orm import Session

from ...models import Team, TeamMembership, User
from ...redemptions import team_points

TEAM_NAME_MAX_LENGTH = Team.name.type.length  # 100
# The only texts the team pages show from ``?error=`` (never free text from the URL).
TEAM_NAME_ERRORS = (
    "Please enter a team name",
    "Team names have at most 100 characters",
    "Team name already exists",
)


def team_name_error(db: Session, name: str, league_id, exclude_team_id=None):
    """Why ``name`` (already stripped) cannot be a team name in this league, or None.

    The messages are translated in the templates (``_(error)``). The database only
    has a case-sensitive unique key on (league, name); "Quizzly Bears" next to
    "quizzly bears" would still be two rows on the score sheet, so the check here
    ignores case (#299).
    """
    if not name:
        return "Please enter a team name"
    if len(name) > TEAM_NAME_MAX_LENGTH:
        return "Team names have at most 100 characters"
    query = db.query(Team).filter(func.lower(Team.name) == name.lower(), Team.league_id == league_id)
    if exclude_team_id is not None:
        query = query.filter(Team.id != exclude_team_id)
    if query.first():
        return "Team name already exists"
    return None


def get_team_members_with_details(db: Session, team_id: int):
    """Get team members with additional details"""
    memberships = db.query(TeamMembership).filter_by(team_id=team_id).all()
    team_members = []
    
    for membership in memberships:
        member = db.query(User).filter_by(id=membership.user_id).first()
        if member:
            joined = membership.joined_at if isinstance(membership.joined_at, datetime) else None
            team_members.append({
                "user": member,
                "is_admin": membership.is_admin,
                "is_captain": membership.is_captain,
                "joined": joined.strftime("%m/%Y") if joined else None,
            })
    
    return team_members

def check_user_permissions(db: Session, user, team_id: int, team):
    """Check if user is admin or owner of the team"""
    is_user_admin = False
    is_user_owner = False
    is_captain = False
    
    if user:
        # Check admin status
        membership = db.query(TeamMembership).filter_by(
            team_id=team_id,
            user_id=user.id,
            is_admin=True
        ).first()
        is_user_admin = membership is not None
        
        # Check captain status
        captain_membership = db.query(TeamMembership).filter_by(
            team_id=team_id,
            user_id=user.id,
            is_captain=True
        ).first()
        is_captain = captain_membership is not None
        
        # Check owner status
        is_user_owner = hasattr(team, 'owner_id') and team.owner_id == user.id
        if is_user_owner:
            is_user_admin = True  # Owner has admin privileges
            
    return is_user_admin, is_user_owner, is_captain

def get_team_total_points(db: Session, team_id: int):
    """Get total points for a team"""
    return team_points(db, team_id)
