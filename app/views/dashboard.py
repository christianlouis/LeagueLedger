#!/usr/bin/env python3
from fastapi import APIRouter, Request, Depends
from sqlalchemy.orm import Session
from sqlalchemy import or_
from sqlalchemy.sql import func
from fastapi.responses import HTMLResponse, RedirectResponse

from ..db import get_db
from ..league_context import scoped_selected_league
from ..league_tables import all_time_record, split_guests
from ..quiz_results import league_standings, published_only
from ..schedule import upcoming_nights
from ..seasons import current_season, season_window
from ..team_stats import team_overview
from ..tenant import league_ids_in_scope
from ..templates_config import templates
from .. import models

router = APIRouter()

PREVIEW_ROWS = 5
RECENT_NIGHTS = 5


def _table_preview(db: Session, league, own_team_ids) -> dict:
    """Top of the current season's table of ``league`` plus the user's own teams.

    Same numbers as the league table (``league_standings`` + guest list); a
    league without results gives no rows and the page shows no table (#299:
    this block used to be three invented teams).
    """
    season = current_season(db, league.id)
    window = season_window(season)
    table = league_standings(db, league.id, cutoff=window.cutoff, until=window.until)
    regulars, _guests = split_guests(league, table, all_time_record(db, league))
    regulars = [entry for entry in regulars if entry["quiz_nights"]]
    rows = list(regulars[:PREVIEW_ROWS])
    own_below = [(index, entry) for index, entry in enumerate(regulars) if index >= PREVIEW_ROWS
                 and entry["id"] in own_team_ids]
    rows += [entry for _index, entry in own_below]
    return {
        "league": league,
        "season": season,
        "rows": rows,
        # An ellipsis row only when teams are really left out before the user's own team.
        "gap": bool(own_below) and own_below[0][0] > PREVIEW_ROWS,
        "total": len(regulars),
    }


@router.get("/")
def user_dashboard(request: Request, db: Session = Depends(get_db)):
    """The player's start page: own teams, their place and their latest quiz nights.

    Everything comes from published quiz nights, the same source as the league
    table and the team page (``team_overview``).
    """
    user_id = request.session.get("user_id")
    if not user_id:
        return RedirectResponse("/auth/login", status_code=303)
    user = db.get(models.User, user_id)
    if not user:
        return RedirectResponse("/auth/login", status_code=303)

    teams = (
        db.query(models.Team)
        .join(models.TeamMembership, models.TeamMembership.team_id == models.Team.id)
        .filter(models.TeamMembership.user_id == user_id)
        .order_by(models.Team.name)
        .all()
    )

    user_teams = []
    recent_nights = []
    for team in teams:
        overview = team_overview(db, team)
        standing = overview["standing"]
        user_teams.append({
            "id": team.id,
            "name": team.name,
            "league_name": team.league.name if team.league else "",
            "rank": standing["rank"] if standing else None,
            "table_size": overview["table_size"],
            "league_points": standing["league_points"] if standing else None,
            "is_guest": overview["is_guest"],
            "nights": len(overview["nights"]),
        })
        for night in overview["nights"][:RECENT_NIGHTS]:
            recent_nights.append({
                "event_id": night["event"].id,
                "date": night["date"],
                "venue": night["venue"],
                "team_id": team.id,
                "team_name": team.name,
                "placement": night["placement"],
                "teams": night["teams"],
                "quiz_points": night["quiz_points"],
            })
    recent_nights.sort(key=lambda night: (night["date"], night["event_id"]), reverse=True)
    recent_nights = recent_nights[:RECENT_NIGHTS]

    ranks = [team["rank"] for team in user_teams if team["rank"]]

    # Nights the user was on a team sheet (check-in, QR scan or added by the quizmaster).
    night_count = (
        db.query(func.count(func.distinct(models.EventPlayer.event_id)))
        .join(models.Event, models.Event.id == models.EventPlayer.event_id)
        .filter(models.EventPlayer.user_id == user_id, published_only())
        .scalar() or 0
    )

    # The table of the league the user plays in; without a team the league this
    # visit is about (inside a pub's bubble its house league).
    scope = league_ids_in_scope()
    playable = [team.league for team in teams if team.league is not None and team.league.is_active]
    league = next((entry for entry in playable if scope is None or entry.id in scope), None)
    if league is None:
        league = scoped_selected_league(db, None)
    table = _table_preview(db, league, {team.id for team in teams}) if league is not None else None
    # #326: what comes next, the next planned quiz night of that league.
    upcoming = upcoming_nights(db, league.id, limit=1) if league is not None else []

    # Join requests waiting for this captain: without mail (or with the mail in
    # the spam folder) the dashboard is where they find them.
    open_requests = (
        db.query(models.Team.id, models.Team.name, func.count(models.TeamJoinRequest.id))
        .join(models.TeamJoinRequest, models.TeamJoinRequest.team_id == models.Team.id)
        .join(models.TeamMembership, models.TeamMembership.team_id == models.Team.id)
        .filter(models.TeamMembership.user_id == user.id,
                or_(models.TeamMembership.is_captain == True,  # noqa: E712
                    models.TeamMembership.is_admin == True),  # noqa: E712
                models.TeamJoinRequest.status == "pending")
        .group_by(models.Team.id, models.Team.name)
        .order_by(models.Team.name)
        .all()
    )

    return templates.TemplateResponse(
        "dashboard/index.html",
        {
            "request": request,
            "user": user,
            "open_requests": [{"team_id": row[0], "team": row[1], "count": row[2]} for row in open_requests],
            "team_count": len(user_teams),
            # Nights of the user's teams; the user's own sheet entries can be fewer (#326).
            "night_count": max([night_count] + [team["nights"] for team in user_teams]),
            "next_night": upcoming[0] if upcoming else None,
            "league": league,
            "best_rank": min(ranks) if ranks else None,
            "user_teams": user_teams,
            "recent_nights": recent_nights,
            "table": table,
        }
    )


@router.get("/scan", response_class=HTMLResponse)
def scan_qr_page(request: Request, db: Session = Depends(get_db)):
    """Render the QR code scanning page."""
    # Get user from session for navbar
    user = None
    user_id = request.session.get("user_id")
    if user_id:
        user = db.query(models.User).get(user_id)
    
    return templates.TemplateResponse("scan_qr.html", {
        "request": request,
        "user": user  # Add user to the context
    })
