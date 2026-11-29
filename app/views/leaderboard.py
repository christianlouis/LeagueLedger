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
from ..quiz_results import (
    league_standings,
    league_venues,
    placement_table,
    recent_result_events,
    timeframe_cutoff,
)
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
    timeframe: str = Query("all", pattern="^(week|month|all)$"),
    league_id: int = Query(None),
    venue: str = Query(None),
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
    if timeframe == "week":
        time_label = "This Week"
    elif timeframe == "month":
        time_label = "This Month"
    else:
        timeframe = "all"  # Ensure valid value
        time_label = "All Time"
    cutoff_date = timeframe_cutoff(timeframe)

    venues = league_venues(db, selected_league.id)
    selected_venue = venue if venue and venue in venues else None

    # League table: league points by placement per quiz night (all
    # quizmasters, manual entry or webhook); quiz points break ties. QR-code
    # points are shown alongside and only rank if the league opts in.
    ranked_teams = league_standings(db, selected_league.id, cutoff=cutoff_date, venue=selected_venue)
    recent_events = recent_result_events(db, selected_league.id, venue=selected_venue)

    table = placement_table(selected_league)
    placement_summary = ", ".join(
        f"{place}. {points}" for place, points in enumerate(table, start=1)
    )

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
            "venues": venues,
            "selected_venue": selected_venue,
            "recent_events": recent_events,
            "placement_table": table,
            "placement_summary": placement_summary,
            "qr_points_tiebreaker": bool(selected_league.qr_points_tiebreaker),
            "user": user  # Add user to the context
        }
    )
