"""Helper functions for team views and actions"""
from datetime import datetime

from sqlalchemy.orm import Session

from ...models import TeamMembership, User
from ...redemptions import team_points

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
