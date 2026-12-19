"""Team-related view functions for rendering templates"""

from fastapi import HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from ...league_context import parse_league_id, scoped_active_leagues, scoped_selected_league
from ...models import Team, TeamJoinRequest, TeamMembership, User
from ...team_stats import team_overview
from ...templates_config import templates
from . import utils


def list_teams_view(request: Request, db: Session):
    """Render the teams list view"""
    league_id = request.query_params.get("league_id")
    selected_league = scoped_selected_league(db, parse_league_id(league_id), request.session.get("user_id"))
    leagues = scoped_active_leagues(db)
    teams = (db.query(Team).filter(Team.league_id == selected_league.id, Team.is_active != False)  # noqa: E712
             .order_by(Team.name).all())
    
    # Get the user's teams to highlight teams they're already in
    user_team_ids = []
    
    # Get user from session for navbar
    user = None
    user_id = request.session.get("user_id")
    if user_id:
        user = db.query(User).get(user_id)
        # Get teams that user is a member of
        memberships = (
            db.query(TeamMembership)
            .join(Team)
            .filter(
                TeamMembership.user_id == user_id,
                Team.league_id == selected_league.id
            )
            .all()
        )
        user_team_ids = [membership.team_id for membership in memberships]
    
    # Get error message if present
    error = request.query_params.get("error")
    
    return templates.TemplateResponse(
        "teams.html", 
        {
            "request": request, 
            "teams": teams,
            "leagues": leagues,
            "selected_league": selected_league,
            "user_team_ids": user_team_ids,
            "user": user,
            "error": error,
            "brand_colors": {
                "irish_green": "#006837",
                "golden_ale": "#FFB400",
                "cream_white": "#F5F0E1",
                "black_stout": "#1A1A1A",
                "guinness_red": "#B22222"
            }
        }
    )

async def join_team_page_view(request: Request, team_id: int, db: Session):
    """Render the join team page"""
    user_id = request.session.get("user_id")
    current_user = db.query(User).get(user_id) if user_id else None
    
    if not current_user:
        return RedirectResponse(f"/auth/login?next=/teams/{team_id}/join", status_code=303)
    
    # Check if team exists
    team = db.query(Team).filter(Team.id == team_id, Team.is_active == True).first()
    if not team:
        return templates.TemplateResponse(
            "error.html",
            {"request": request, "error": "Team not found"}
        )
    
    # Check if user is already a member
    existing_membership = db.query(TeamMembership).filter(
        TeamMembership.team_id == team_id, 
        TeamMembership.user_id == current_user.id
    ).first()
    
    if existing_membership:
        return templates.TemplateResponse(
            "teams/join_team.html",
            {
                "request": request, 
                "team": team, 
                "error": "You are already a member of this team"
            }
        )
    
    # Check if there's a pending join request
    pending_request = db.query(TeamJoinRequest).filter(
        TeamJoinRequest.team_id == team_id,
        TeamJoinRequest.user_id == current_user.id,
        TeamJoinRequest.status == "pending"
    ).first()
    
    if pending_request:
        return templates.TemplateResponse(
            "teams/join_team.html",
            {
                "request": request, 
                "team": team, 
                "error": "You already have a pending join request for this team"
            }
        )
    
    return templates.TemplateResponse(
        "teams/join_team.html",
        {"request": request, "team": team, "is_open": team.is_open}
    )

def _wallet_context(request: Request, db: Session, user, team) -> dict:
    """Wallet pass buttons (#180): only for members, only for configured wallets."""
    from ... import wallet
    from ..quizmaster import csrf_token

    apple, google = wallet.apple_enabled(), wallet.google_enabled()
    if not (apple or google) or not wallet.can_add(db, user, team):
        return {"show": False}
    passes = wallet.user_passes(db, user.id, team.id)
    return {
        "show": True,
        "apple": apple,
        "google": google,
        "pass": passes[0] if passes else None,
        "csrf_token": csrf_token(request),
        "flag": request.query_params.get("wallet") or "",
    }


NIGHT_FLAGS = ("signed", "withdrawn", "sent", "limit", "empty", "error")


def _nights_context(request: Request, db: Session, user, team, is_member: bool) -> dict:
    """Sign-up for the next quiz nights (members) and the captain's news box."""
    from ... import night_signups
    from ..quizmaster import csrf_token

    if not user or not is_member or not team.league_id:
        return {"show": False}
    nights = night_signups.open_nights(db, team)
    signed = night_signups.signed_event_ids(db, team.id, [night.id for night in nights])
    counts = {event_id: len(names) for event_id, names in
              night_signups.signups_by_event(db, [night.id for night in nights]).items()}
    league = team.league
    pub = getattr(league, "pub", None) if league else None
    booking = None
    if pub is not None and (getattr(pub, "booking_mode", "none") or "none") != "none":
        booking = pub.slug
    can_lead = night_signups.can_lead_team(db, user, team)
    flag = request.query_params.get("nights") or ""
    return {
        "show": True,
        "nights": nights,
        "signed": signed,
        "counts": counts,
        "booking_slug": booking,
        "can_lead": can_lead,
        "news_left": night_signups.team_news_left(db, team) if can_lead else 0,
        "news_max": night_signups.NEWS_MAX,
        "news_per_day": night_signups.TEAM_NEWS_PER_DAY,
        "csrf_token": csrf_token(request),
        "flag": flag if flag in NIGHT_FLAGS else "",
    }


# Messages the join actions put into ``?message=``; anything else is ignored.
TEAM_NOTICES = (
    "You have joined the team successfully",
    "Your join request has been submitted for approval",
    "Your join request is pending approval",
)


def team_detail_view(request: Request, team_id: int, db: Session):
    """Render the team detail page"""
    # Get team
    team = db.query(Team).filter_by(id=team_id).first()
    if not team:
        raise HTTPException(status_code=404, detail="Team not found")
    
    # Get user from session for navbar
    user = None
    user_id = request.session.get("user_id")
    is_team_member = False
    
    if user_id:
        user = db.query(User).get(user_id)
        
        # Check if user is a team member
        team_membership = db.query(TeamMembership)\
            .filter(TeamMembership.user_id == user_id, TeamMembership.team_id == team_id)\
            .first()
        
        is_team_member = team_membership is not None
    
    # Get team members with user info
    team_members = utils.get_team_members_with_details(db, team_id)
    
    # Check if user is admin or owner
    is_user_admin, is_user_owner, is_captain = utils.check_user_permissions(db, user, team_id, team)
    
    # Season standing and every quiz night, from booked results only (#211).
    overview = team_overview(db, team)
    qr_points = utils.get_team_total_points(db, team_id)
    is_open = getattr(team, 'is_open', False)
    wallet_ctx = _wallet_context(request, db, user, team)
    nights_ctx = _nights_context(request, db, user, team, is_team_member)

    error = request.query_params.get("error")

    # Join requests: captains decide them here (the mail link is only a
    # shortcut), and the requester sees that the request is on its way.
    pending_requests = []
    own_request_pending = False
    if user and (is_user_admin or is_user_owner or is_captain):
        pending_requests = (
            db.query(TeamJoinRequest)
            .filter(TeamJoinRequest.team_id == team_id, TeamJoinRequest.status == "pending")
            .order_by(TeamJoinRequest.id)
            .all()
        )
    elif user and not is_team_member:
        own_request_pending = db.query(TeamJoinRequest.id).filter(
            TeamJoinRequest.team_id == team_id, TeamJoinRequest.user_id == user.id,
            TeamJoinRequest.status == "pending").first() is not None
    notice = request.query_params.get("message")

    return templates.TemplateResponse(
        "team_detail.html",
        {
            "request": request,
            "team": team,
            "team_members": team_members,
            "overview": overview,
            "qr_points": qr_points,
            "is_user_admin": is_user_admin,
            "is_user_owner": is_user_owner,
            "is_team_member": is_team_member,
            "is_captain": is_captain,
            "user": user,
            "is_open": is_open,
            "wallet": wallet_ctx,
            "nights": nights_ctx,
            "error": error if error in utils.TEAM_NAME_ERRORS else None,
            "pending_requests": pending_requests,
            "own_request_pending": own_request_pending,
            "notice": notice if notice in TEAM_NOTICES else None,
        }
    )
