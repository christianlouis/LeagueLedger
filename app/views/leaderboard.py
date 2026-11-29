#!/usr/bin/env python3
"""
Leaderboard views for displaying team rankings.
"""
from fastapi import APIRouter, Depends, Request, Query
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session
from sqlalchemy import func, desc
from datetime import datetime, timedelta

from ..db import SessionLocal
from ..models import Team, TeamMembership, QRCode, QRRedemption, User
from ..redemptions import counted_redemption_join
from ..league_context import get_active_leagues, resolve_selected_league
from ..templates_config import templates

router = APIRouter()

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

@router.get("/", response_class=HTMLResponse)
async def show_leaderboard(
    request: Request, 
    timeframe: str = Query("all", regex="^(week|month|all)$"),
    league_id: int = Query(None),
    db: Session = Depends(get_db)
):
    """Show the leaderboard with team rankings."""
    
    # Get user from session for navbar
    user = None
    user_id = request.session.get("user_id")
    if user_id:
        user = db.query(User).get(user_id)

    selected_league = resolve_selected_league(db, league_id)
    leagues = get_active_leagues(db)
    
    # Define cutoff date based on timeframe
    cutoff_date = None
    if timeframe == "week":
        cutoff_date = datetime.now() - timedelta(days=7)
        time_label = "This Week"
    elif timeframe == "month":
        cutoff_date = datetime.now() - timedelta(days=30)
        time_label = "This Month"
    else:
        timeframe = "all"  # Ensure valid value
        time_label = "All Time"

    # Points come from the redemption audit table: every use of a multi-use
    # code counts, and the time filter lives in the join so teams without
    # recent redemptions still show up with 0 points.
    query = db.query(
        Team.id,
        Team.name,
        func.coalesce(func.sum(QRRedemption.points), 0).label('total_points')
    ).outerjoin(
        QRRedemption,
        counted_redemption_join(cutoff_date)
    ).filter(Team.league_id == selected_league.id)
    
    # Group and order
    teams_ranking = query.group_by(Team.id, Team.name).order_by(desc('total_points')).all()
    
    # Add ranks
    ranked_teams = []
    for idx, team in enumerate(teams_ranking):
        ranked_teams.append({
            'rank': idx + 1,
            'id': team.id,
            'name': team.name,
            'points': team.total_points,
            'change': 0  # Placeholder for rank change - would require historical data
        })
    
    # Get top 3 teams for podium display
    top_teams = ranked_teams[:3] if len(ranked_teams) >= 3 else ranked_teams + [None] * (3 - len(ranked_teams))

    return templates.TemplateResponse(
        "leaderboard.html", 
        {
            "request": request,
            "teams": ranked_teams,
            "top_teams": top_teams,
            "timeframe": timeframe,
            "time_label": time_label,
            "leagues": leagues,
            "selected_league": selected_league,
            "user": user  # Add user to the context
        }
    )
