#!/usr/bin/env python3
"""
Redeem a QR code and attribute points to a team.
"""
import os
from urllib.parse import quote
from fastapi import APIRouter, Depends, Request, Form, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session
from datetime import datetime
from ..db import SessionLocal
from ..models import QRCode, User, Team, TeamMembership, TeamAchievement
from ..templates_config import templates
from ..league_context import get_default_league, qr_code_league_id
from ..utils.rate_limit import RateLimiter, client_key
from ..redemptions import RedemptionRefused, code_exhausted, redeem
from ..players import record_user_attendance
from ..team_claim import TeamChoiceError, claimable_teams, resolve_team_choice
from ..team_claim import user_teams as list_user_teams

router = APIRouter()

# Get base URL from environment variable or use default
BASE_URL = os.environ.get("LEAGUELEDGER_BASE_URL", "https://rover.leagueledger.net")

# Abuse limits: code lookups (guessing) and redemptions per user / client IP.
lookup_limiter = RateLimiter(max_requests=30, window_seconds=60)
redeem_limiter = RateLimiter(max_requests=10, window_seconds=60)


def rate_limited_response(request: Request, user=None):
    return templates.TemplateResponse(
        "error.html",
        {
            "request": request,
            "error_title": "Too Many Attempts",
            "error_message": "Too many attempts. Please wait a minute and try again.",
            "user": user,
        },
        status_code=429,
    )


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

# NOTE: /scan must be registered before /{code}, otherwise it is shadowed.
@router.get("/scan", response_class=HTMLResponse)
def scan_qr_code(request: Request, db: Session = Depends(get_db)):
    """
    Display the QR code scanner page
    """
    # Get user from session for navbar
    user = None
    user_id = request.session.get("user_id")
    if user_id:
        user = db.query(User).get(user_id)
        
    return templates.TemplateResponse("scan_qr.html", {
        "request": request,
        "user": user  # Add user to the context
    })

@router.get("/{code}", response_class=HTMLResponse)
def redeem_code(code: str, request: Request, db: Session = Depends(get_db)):
    """
    Display a page to let the user choose which team to apply points to.
    No login required.
    """
    # Get user from session for navbar
    user = None
    user_id = request.session.get("user_id")
    if user_id:
        user = db.query(User).get(user_id)

    if not lookup_limiter.allow(client_key(request)):
        return rate_limited_response(request, user)

    # Find the QR code record
    qr_code = db.query(QRCode).filter_by(code=code).first()
    
    # Handle invalid or already used codes
    if not qr_code:
        return templates.TemplateResponse(
            "error.html", 
            {
                "request": request,
                "error_title": "Invalid Code",
                "error_message": "This QR code is invalid or does not exist.",
                "user": user  # Add user to the context
            }
        )
    
    if code_exhausted(qr_code):
        return templates.TemplateResponse(
            "error.html", 
            {
                "request": request,
                "error_title": "Code Already Used",
                "error_message": "This QR code has already been redeemed.",
                "user": user  # Add user to the context
            }
        )
    
    # Check expiration if applicable
    if qr_code.expires_at and qr_code.expires_at < datetime.now():
        return templates.TemplateResponse(
            "error.html", 
            {
                "request": request,
                "error_title": "Expired Code",
                "error_message": "This QR code has expired and can no longer be redeemed.",
                "user": user  # Add user to the context
            }
        )

    effective_league_id = qr_code_league_id(qr_code)
    if not effective_league_id:
        effective_league_id = get_default_league(db).id

    # Not logged in: log in (or register) first and come straight back here.
    if not user:
        return RedirectResponse(url=f"/auth/login?next=/redeem/{quote(code, safe='')}", status_code=303)

    # Your teams in the code's league, plus teams nobody registered yet and
    # the option to register a new team right here at the table.
    user_teams = list_user_teams(db, user, effective_league_id)
    open_teams = claimable_teams(db, effective_league_id, exclude_ids=[team.id for team in user_teams])

    return templates.TemplateResponse("redeem.html", {
        "request": request,
        "ticket": qr_code,  # Using the same template variable name for compatibility
        "user_teams": user_teams,
        "my_teams": user_teams,
        "open_teams": open_teams,
        "has_achievement": bool(qr_code.achievement_name),
        "base_url": BASE_URL,
        "user": user  # Add user to the context
    })

@router.post("/apply/{code}")
async def apply_code(
    request: Request,
    code: str,
    db: Session = Depends(get_db)
):
    """
    Apply the QR code to a selected team and award points and/or achievements
    """
    # Get user from session for navbar
    user = None
    user_id = request.session.get("user_id")
    if user_id:
        user = db.query(User).get(user_id)
    if not user:
        return templates.TemplateResponse(
            "error.html", 
            {
                "request": request,
                "error_title": "Login Required",
                "error_message": "You must be logged in to redeem QR codes.",
                "user": None
            },
            status_code=401,
        )

    if not redeem_limiter.allow(client_key(request)):
        return rate_limited_response(request, user)
    
    form_data = await request.form()

    # Get the QR code
    qr_code = db.query(QRCode).filter_by(code=code).first()
    if not qr_code:
        return templates.TemplateResponse(
            "error.html",
            {
                "request": request,
                "error_title": "Invalid Code",
                "error_message": "This QR code is invalid or does not exist.",
                "user": user  # Add user to the context
            }
        )
    
    # Check expiration if applicable
    if qr_code.expires_at and qr_code.expires_at < datetime.now():
        return templates.TemplateResponse(
            "error.html",
            {
                "request": request,
                "error_title": "Expired Code",
                "error_message": "This QR code has expired and can no longer be redeemed.",
                "user": user  # Add user to the context
            }
        )

    effective_league_id = qr_code_league_id(qr_code)
    if not effective_league_id:
        effective_league_id = get_default_league(db).id

    # Your team, a team nobody registered yet, or a brand-new team (app/team_claim.py).
    try:
        team = resolve_team_choice(db, user, effective_league_id,
                                   form_data.get("team_id"), form_data.get("new_team_name"))
    except TeamChoiceError as refused:
        db.rollback()
        return templates.TemplateResponse(
            "error.html",
            {
                "request": request,
                "error_title": "Team Selection Required",
                "error_message": refused.message,
                "user": user
            },
            status_code=400,
        )

    # Claim one use atomically and write the audit row (app/redemptions.py):
    # single-use once, multi-use up to max_uses, every code once per team/user.
    try:
        redeem(
            db,
            qr_code,
            user_id=user.id,
            team_id=team.id,
            league_id=effective_league_id,
            client_ip=request.client.host if request.client else None,
        )
    except RedemptionRefused as refused:
        return templates.TemplateResponse(
            "error.html",
            {
                "request": request,
                "error_title": refused.title,
                "error_message": refused.message,
                "user": user
            },
            status_code=refused.status_code,
        )
    
    # A code handed out at a quiz night also puts the claiming player on
    # that night's player list (individual table).
    if qr_code.event is not None:
        record_user_attendance(db, qr_code.event, user, team.id, source="qr")

    # Handle achievements if present
    if qr_code.achievement_name:
        achievement = TeamAchievement(
            team_id=team.id,
            name=qr_code.achievement_name,
            description=qr_code.description,
            event_id=qr_code.event_id,
            qr_code_id=qr_code.id,
            achieved_at=datetime.now()
        )
        db.add(achievement)
    
    db.commit()
    
    # Return the success page with appropriate information
    return templates.TemplateResponse(
        "redeem_success.html",
        {
            "request": request,
            "points": qr_code.points,
            "achievement": qr_code.achievement_name if qr_code.achievement_name else None,
            "team": team,
            "event": qr_code.event if qr_code.event else None,
            "base_url": BASE_URL,
            "user": user  # Add user to the context
        }
    )

@router.post("/manual")
async def manual_code_entry(
    request: Request,
    code: str = Form(...),
    db: Session = Depends(get_db)
):
    """
    Handle manual code entry from the form.
    This redirects to the normal redeem flow after validating the code.
    """
    # Get user from session for navbar
    user = None
    user_id = request.session.get("user_id")
    if user_id:
        user = db.query(User).get(user_id)

    if not lookup_limiter.allow(client_key(request)):
        return rate_limited_response(request, user)

    # Check if the code exists
    qr_code = db.query(QRCode).filter_by(code=code).first()
    
    if not qr_code:
        return templates.TemplateResponse(
            "error.html",
            {
                "request": request,
                "error_title": "Invalid Code",
                "error_message": "The code you entered is invalid or does not exist.",
                "user": user  # Add user to the context
            }
        )
    
    # Check if already used (for single-use codes)
    if code_exhausted(qr_code):
        return templates.TemplateResponse(
            "error.html",
            {
                "request": request,
                "error_title": "Code Already Used",
                "error_message": "This code has already been redeemed.",
                "user": user  # Add user to the context
            }
        )
    
    # Redirect to the regular redeem flow
    return RedirectResponse(f"/redeem/{quote(code, safe='')}", status_code=303)
