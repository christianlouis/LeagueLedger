#!/usr/bin/env python3
"""
Redeem a QR code and attribute points to a team.
"""
import os
from urllib.parse import quote
import logging
from fastapi import APIRouter, BackgroundTasks, Depends, Request, Form, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from datetime import datetime
from ..base_url import public_base_url
from ..db import SessionLocal
from ..models import League, QRCode, User, Team, TeamMembership, TeamAchievement
from .. import tenant
from ..templates_config import templates
from ..league_context import get_default_league, qr_code_league_id
from .checkin import qr_off as checkin_qr_off
from ..utils.rate_limit import RateLimiter, client_key
from ..redemptions import RedemptionRefused, code_exhausted, redeem
from ..players import record_user_attendance
from ..team_claim import TeamChoiceError, claimable_teams, resolve_team_choice
from ..team_claim import user_teams as list_user_teams
from ..i18n import mail_language, request_language, translate
from ..models import TeamJoinRequest
from ..winner_cards import (
    PRIZE_TITLES,
    CardUnbound,
    JoinWindowClosed,
    WinnerCardError,
    bind_card,
    is_winner_card,
    join_bound_team,
    join_window_open,
    night_cancelled,
    placement_mismatch,
    refuse_other_team,
)

logger = logging.getLogger(__name__)

router = APIRouter()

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
    
    if night_cancelled(qr_code):
        return _cancelled_response(request, user)

    # Winner cards stay scannable for the whole team; the join enforces max_uses.
    if not is_winner_card(qr_code) and code_exhausted(qr_code):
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
    tenant.enter_league(request, db.get(League, effective_league_id), db=db, user=user)
    if checkin_qr_off(db.get(League, effective_league_id)):
        return _error(request, user, "No QR codes here",
                      "This pub does not use QR codes at the moment. Your quizmaster enters the results.", 404)

    # Not logged in: log in (or register) first and come straight back here.
    if not user:
        return RedirectResponse(url=f"/auth/login?next=/redeem/{quote(code, safe='')}", status_code=303)

    # A winner card that a team already registered: one tap to join that team.
    if is_winner_card(qr_code) and qr_code.bound_team_id is not None:
        return templates.TemplateResponse("redeem_card_join.html", {
            "request": request,
            "ticket": qr_code,
            "prize_title": PRIZE_TITLES[qr_code.prize],
            "team": qr_code.bound_team,
            "event": qr_code.event,
            "window_open": join_window_open(qr_code),
            "by_request": bool(qr_code.join_by_request),
            "user": user,
        })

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
        "prize_title": PRIZE_TITLES.get(qr_code.prize or ""),
        "base_url": public_base_url(request),
        "user": user  # Add user to the context
    })

@router.post("/apply/{code}")
async def apply_code(
    request: Request,
    code: str,
    background_tasks: BackgroundTasks,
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
    tenant.enter_league(request, db.get(League, effective_league_id))
    if checkin_qr_off(db.get(League, effective_league_id)):
        return _error(request, user, "No QR codes here",
                      "This pub does not use QR codes at the moment. Your quizmaster enters the results.", 404)

    if is_winner_card(qr_code):
        if night_cancelled(qr_code):
            return _cancelled_response(request, user)
        response, join_request_id = apply_winner_card(request, db, user, qr_code, effective_league_id, form_data)
        if join_request_id is not None:
            await notify_captains(request, db, join_request_id, background_tasks)
        return response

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
        redemption = redeem(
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
            "points": redemption.points,
            "achievement": qr_code.achievement_name if qr_code.achievement_name else None,
            "team": team,
            "event": qr_code.event if qr_code.event else None,
            "base_url": public_base_url(request),
            "user": user  # Add user to the context
        }
    )

def _error(request: Request, user, title: str, message: str, status_code: int, **params):
    if params:
        message = translate(message, request_language(request)) % params
    return templates.TemplateResponse(
        "error.html",
        {"request": request, "error_title": title, "error_message": message, "user": user},
        status_code=status_code,
    )


def _cancelled_response(request: Request, user):
    return _error(request, user, "Quiz night cancelled",
                  "This quiz night was cancelled, so its winner cards no longer work.", 410)


def _back_to_card(code: str) -> RedirectResponse:
    return RedirectResponse(url=f"/redeem/{quote(code, safe='')}", status_code=303)


def apply_winner_card(request: Request, db: Session, user: User, qr_code: QRCode, league_id: int, form_data):
    """Winner card (#261): the first scan binds the card to a team, later scans join it.

    Returns ``(response, join_request_id)``; the id is set when a join request
    for the captain was created, so the caller can notify the captains.
    Two phones racing (same new team name, a double tap) end in a unique
    constraint: roll back and show the card again, which then reflects the winner.
    """
    code = qr_code.code
    try:
        if qr_code.bound_team_id is not None:
            return _join_card(request, db, user, qr_code)
        return _bind_card(request, db, user, qr_code, league_id, form_data), None
    except WinnerCardError as refused:
        db.rollback()
        return _error(request, user, refused.title, refused.message, refused.status_code, **refused.params), None
    except (JoinWindowClosed, CardUnbound):
        db.rollback()
        return _back_to_card(code), None
    except IntegrityError:
        db.rollback()
        return _back_to_card(code), None


def _join_card(request: Request, db: Session, user: User, qr_code: QRCode):
    card_id, user_id, prize = qr_code.id, user.id, qr_code.prize
    result = join_bound_team(db, card_id, user_id)
    join_request_id = result.join_request.id if result.join_request is not None else None
    db.commit()
    card = db.get(QRCode, card_id)
    return templates.TemplateResponse("redeem_card_success.html", {
        "request": request, "user": db.get(User, user_id), "ticket": card, "team": result.team,
        "prize_title": PRIZE_TITLES[prize], "event": card.event,
        "registered": False, "joined": result.joined, "already_done": result.already_done,
        "requested": result.requested,
        "points": 0, "achievement": None, "mismatch": None,
    }), join_request_id


def _bind_card(request: Request, db: Session, user: User, qr_code: QRCode, league_id: int, form_data):
    # Teams the binder was in before: a card bound to a team with members joins by request.
    own_team_ids = {row[0] for row in db.query(TeamMembership.team_id).filter(TeamMembership.user_id == user.id)}
    try:
        team = resolve_team_choice(db, user, league_id, form_data.get("team_id"), form_data.get("new_team_name"))
    except TeamChoiceError as refused:
        db.rollback()
        return _error(request, user, "Team Selection Required", refused.message, 400)
    refuse_other_team(db, qr_code, user, team.id)
    if not bind_card(db, qr_code, team):
        # Somebody at another phone registered the card a moment ago: join that team instead.
        db.rollback()
        return _back_to_card(qr_code.code)
    other_members = db.query(TeamMembership.id).filter(
        TeamMembership.team_id == team.id, TeamMembership.user_id != user.id).first() is not None
    qr_code.join_by_request = bool(other_members or team.id in own_team_ids)
    # Points (if any) and the audit row are booked exactly once, with the binding.
    try:
        redeem(db, qr_code, user_id=user.id, team_id=team.id, league_id=league_id,
               client_ip=request.client.host if request.client else None)
    except RedemptionRefused as refused:
        db.rollback()
        return _error(request, user, refused.title, refused.message, refused.status_code)
    if qr_code.event is not None:
        record_user_attendance(db, qr_code.event, user, team.id, source="qr")
    if qr_code.achievement_name:
        db.add(TeamAchievement(team_id=team.id, name=qr_code.achievement_name, description=qr_code.description,
                               event_id=qr_code.event_id, qr_code_id=qr_code.id, achieved_at=datetime.now()))
    mismatch = placement_mismatch(qr_code.event, qr_code, team.id)
    points = qr_code.points or 0
    achievement = qr_code.achievement_name
    db.commit()
    return templates.TemplateResponse("redeem_card_success.html", {
        "request": request, "user": user, "ticket": qr_code, "team": team,
        "prize_title": PRIZE_TITLES[qr_code.prize], "event": qr_code.event,
        "registered": True, "joined": False, "already_done": False, "requested": False,
        "points": points, "achievement": achievement, "mismatch": mismatch,
    })


async def notify_captains(request: Request, db: Session, join_request_id: int, background_tasks: BackgroundTasks):
    """Mail the captains about a join request a winner card created (best effort)."""
    from ..utils.mail import send_team_join_request_notification

    join_request = db.get(TeamJoinRequest, join_request_id)
    if join_request is None or join_request.team is None or join_request.user is None:
        return
    captains = db.query(User).join(TeamMembership, TeamMembership.user_id == User.id).filter(
        TeamMembership.team_id == join_request.team_id, TeamMembership.is_captain == True  # noqa: E712
    ).all()
    from ..push import notify_join_request_later
    background_tasks.add_task(notify_join_request_later, [captain.id for captain in captains],
                              join_request.user.username, join_request.team.name, join_request.team_id)
    for captain in captains:
        if not captain.email:
            continue
        try:
            await send_team_join_request_notification(
                captain_email=captain.email,
                captain_name=captain.username,
                requester_name=join_request.user.username,
                team_name=join_request.team.name,
                message=join_request.message or "",
                approval_token=join_request.request_token,
                background_tasks=background_tasks,
                lang=mail_language(captain, request),
            )
        except Exception:  # pragma: no cover - mail problems never break the scan
            logger.exception("Join request mail for team %s failed", join_request.team_id)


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
    if not is_winner_card(qr_code) and code_exhausted(qr_code):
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
