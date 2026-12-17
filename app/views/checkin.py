#!/usr/bin/env python3
"""Player check-in: scan the table QR code, pick your team, done.

The QR code is permanent per league and venue (print it once, stick it on
the tables). Scanning it on a quiz night records the player for the team
they play with *tonight*, which feeds the individual player table even when
people switch teams. The link is signed so nobody can make up check-in links
for other leagues or venues.
"""
import base64
import hmac
import io
from datetime import date
from typing import Optional
from urllib.parse import quote, urlencode

import qrcode
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import localtime, sheet_codes, tenant
from ..db import SessionLocal
from ..models import League, User
from ..players import clean_name, record_user_attendance
from ..pubs import LeagueFrozenError
from ..quiz_results import ResultValidationError, can_enter_results, find_or_create_quiz_night, normalize_venue
from ..security_config import get_secret_key, sign_value
from ..team_claim import TeamChoiceError, claimable_teams, resolve_team_choice, user_teams
from ..templates_config import templates
from ..utils.rate_limit import RateLimiter, client_key
from .quizmaster import csrf_token, csrf_valid

router = APIRouter()

PURPOSE = "checkin"
SHEET_SESSION_KEY = "sheet_checkin_id"
checkin_limiter = RateLimiter(max_requests=10, window_seconds=60)
SIG_LENGTH = 24


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def checkin_signature(league_id: int, venue: str) -> str:
    return sign_value(get_secret_key(), PURPOSE, f"{league_id}:{normalize_venue(venue)}")[:SIG_LENGTH]


def signature_ok(league_id: int, venue: str, sig: Optional[str]) -> bool:
    return bool(sig) and hmac.compare_digest(checkin_signature(league_id, venue), str(sig))


def checkin_path(league: League, venue: str) -> str:
    return f"/checkin/{league.slug}?" + urlencode({"venue": venue, "sig": checkin_signature(league.id, venue)})


def _context(request, user, league, venue, sig, **extra):
    ctx = {
        "request": request,
        "user": user,
        "league": league,
        "venue": venue,
        "sig": sig,
        "today": localtime.local_today(),
        "csrf_token": csrf_token(request),
    }
    ctx.update(extra)
    return ctx


def _load(db: Session, slug: str, venue: str, sig: Optional[str]):
    league = db.query(League).filter(League.slug == slug.lower(), League.is_active == True, League.pub_group_id.is_(None)).first()
    venue = " ".join((venue or "").split())
    if league is None or not venue or not signature_ok(league.id, venue, sig):
        return None, venue
    return league, venue


def qr_off(league: Optional[League]) -> bool:
    """The league's pub switched QR features off (Pub.qr_enabled): no check-in by QR code."""
    pub = getattr(league, "pub", None)
    return pub is not None and pub.qr_enabled is False


def _qr_off_page(request, user, league):
    tenant.enter_league(request, league)
    return templates.TemplateResponse(
        "error.html",
        {"request": request, "user": user, "error_title": "No QR check-in here",
         "error_message": "This pub does not use QR codes at the moment. Your quizmaster enters the results."},
        status_code=404,
    )


def _invalid(request, user):
    return templates.TemplateResponse(
        "error.html",
        {"request": request, "user": user, "error_title": "Invalid check-in code",
         "error_message": "This check-in code is not valid. Please scan the code on your table again."},
        status_code=404,
    )


@router.get("/poster", response_class=HTMLResponse)
def checkin_poster(request: Request, league_id: int = Query(...), venue: str = Query(..., max_length=200),
                   db: Session = Depends(get_db)):
    """Printable A4 poster with the permanent check-in QR code (quizmasters only)."""
    user = db.get(User, request.session.get("user_id") or 0)
    league = db.get(League, league_id)
    venue = " ".join(venue.split())
    if user is None:
        return RedirectResponse(url="/auth/login?next=" + quote(str(request.url.path) + "?" + request.url.query),
                                status_code=303)
    if league is None or not venue or not can_enter_results(db, user, league.id, venue) or qr_off(league):
        return RedirectResponse(url="/quizmaster/", status_code=303)
    url = str(request.base_url).rstrip("/") + checkin_path(league, venue)
    image = qrcode.make(url, box_size=12, border=2)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    data_uri = "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")
    return templates.TemplateResponse(
        "checkin/poster.html",
        {"request": request, "user": user, "league": league, "venue": venue, "url": url, "qr_data_uri": data_uri},
    )


# --------------------------------------------------------------------------- #
# Team card: check in by answer-sheet code (app.sheet_codes)                   #
# --------------------------------------------------------------------------- #

def _load_sheet(db: Session, slug: str, venue: str, night: str, sig: Optional[str]):
    league = db.query(League).filter(League.slug == slug.lower(), League.is_active == True,
                                     League.pub_group_id.is_(None)).first()
    venue = " ".join((venue or "").split())
    try:
        day = date.fromisoformat((night or "")[:10])
    except ValueError:
        return None, venue, None
    if league is None or not venue or not sheet_codes.signature_ok(league.id, venue, day, sig):
        return None, venue, None
    return league, venue, day


def _sheet_context(request, user, league, venue, day, sig, code, **extra):
    ctx = {
        "request": request,
        "user": user,
        "league": league,
        "venue": venue,
        "night": day,
        "sig": sig,
        "code": code,
        "valid_until": sheet_codes.valid_until(day),
        "csrf_token": csrf_token(request),
        "name": "",
        "team_name": "",
    }
    ctx.update(extra)
    return ctx


def _sheet_closed(request, user, league, venue, day, sig, code, today):
    message = ("Check-in opens on the quiz day." if today < day else
               "This team card has expired: check-in is open for 7 days after the quiz night.")
    return templates.TemplateResponse(
        "checkin/sheet.html", _sheet_context(request, user, league, venue, day, sig, code, closed=message),
        status_code=410 if today > day else 400,
    )


@router.get("/{slug}/team", response_class=HTMLResponse)
def sheet_checkin_page(request: Request, slug: str, venue: str = Query("", max_length=200),
                       night: str = Query("", max_length=10), code: str = Query("", max_length=12),
                       sig: Optional[str] = Query(None, max_length=64), db: Session = Depends(get_db)):
    """Team card QR: players check in for their team's answer-sheet code, an account is optional."""
    user = db.get(User, request.session.get("user_id") or 0)
    league, venue, day = _load_sheet(db, slug, venue, night, sig)
    team_code = sheet_codes.clean_code(code)
    if league is None or team_code is None:
        return _invalid(request, user)
    if qr_off(league):
        return _qr_off_page(request, user, league)
    tenant.enter_league(request, league, db=db, user=user)
    today = localtime.local_today()
    if not sheet_codes.window_open(day, today):
        return _sheet_closed(request, user, league, venue, day, sig, team_code, today)
    return templates.TemplateResponse(
        "checkin/sheet.html", _sheet_context(request, user, league, venue, day, sig, team_code))


@router.post("/{slug}/team", response_class=HTMLResponse)
async def sheet_checkin_submit(request: Request, slug: str, db: Session = Depends(get_db)):
    user = db.get(User, request.session.get("user_id") or 0)
    form = await request.form()
    league, venue, day = _load_sheet(db, slug, form.get("venue") or "", form.get("night") or "", form.get("sig"))
    team_code = sheet_codes.clean_code(form.get("code"))
    if league is None or team_code is None:
        return _invalid(request, user)
    if qr_off(league):
        return _qr_off_page(request, user, league)
    tenant.enter_league(request, league)  # look only: a POST never changes the stored home pub
    sig = form.get("sig")
    today = localtime.local_today()
    if not sheet_codes.window_open(day, today):
        return _sheet_closed(request, user, league, venue, day, sig, team_code, today)
    name = clean_name(form.get("name"))
    team_name = clean_name(form.get("team_name"))
    error = None
    if not csrf_valid(request, form.get("csrf_token")):
        error = "Your form expired. Please try again."
    elif not checkin_limiter.allow(client_key(request)):
        error = "Too many attempts. Please wait a minute and try again."
    elif user is None and not name:
        error = "Please enter your name."
    if error is None:
        try:
            # Team mates scan at the same moment: a lost race on the per-night name key is retried once.
            for attempt in (1, 2):
                try:
                    event = find_or_create_quiz_night(db, league, venue, day)
                    checkin = sheet_codes.record_checkin(db, event, team_code, name, user=user, team_name=team_name,
                                                         claim_id=request.session.get(SHEET_SESSION_KEY))
                    db.commit()
                    break
                except IntegrityError:
                    db.rollback()
                    if attempt == 2:
                        raise
            # Logging in afterwards ("Was hatte ich falsch?") takes this check-in over.
            if user is None:
                request.session[SHEET_SESSION_KEY] = checkin.id
            else:
                request.session.pop(SHEET_SESSION_KEY, None)
            return templates.TemplateResponse(
                "checkin/sheet_success.html",
                _sheet_context(request, user, league, venue, day, sig, team_code,
                               name=user.username if user else name, event=event,
                               login_next=quote(sheet_codes.checkin_path(league, venue, day, team_code), safe="")),
            )
        except ResultValidationError as exc:
            db.rollback()
            error = ("Someone already checked in under this name tonight. Add your last initial, e.g. \"Anna M.\"."
                     if str(exc) == "name_checked_in" else
                     "Someone with an account already checked in under this name. Log in, or add your last name.")
        except LeagueFrozenError:
            db.rollback()
            error = "Check-in is closed: this pub's league is paused."
    return templates.TemplateResponse(
        "checkin/sheet.html",
        _sheet_context(request, user, league, venue, day, sig, team_code, error=error, name=name, team_name=team_name),
        status_code=400,
    )


@router.get("/{slug}", response_class=HTMLResponse)
def checkin_page(request: Request, slug: str, venue: str = Query("", max_length=200),
                 sig: Optional[str] = Query(None, max_length=64), db: Session = Depends(get_db)):
    user = db.get(User, request.session.get("user_id") or 0)
    league, venue = _load(db, slug, venue, sig)
    if league is None:
        return _invalid(request, user)
    if qr_off(league):
        return _qr_off_page(request, user, league)
    tenant.enter_league(request, league, db=db, user=user)  # the login page already wears the pub's look
    if user is None:
        return RedirectResponse(url="/auth/login?next=" + quote(checkin_path(league, venue), safe=""), status_code=303)
    mine = user_teams(db, user, league.id)
    return templates.TemplateResponse(
        "checkin/checkin.html",
        _context(request, user, league, venue, sig, my_teams=mine,
                 open_teams=claimable_teams(db, league.id, exclude_ids=[team.id for team in mine])),
    )


@router.post("/{slug}", response_class=HTMLResponse)
async def checkin_submit(request: Request, slug: str, db: Session = Depends(get_db)):
    user = db.get(User, request.session.get("user_id") or 0)
    form = await request.form()
    league, venue = _load(db, slug, form.get("venue") or "", form.get("sig"))
    tenant.enter_league(request, league)  # look only: a POST never changes the stored home pub
    if league is None:
        return _invalid(request, user)
    if qr_off(league):
        return _qr_off_page(request, user, league)
    if user is None:
        return RedirectResponse(url="/auth/login?next=" + quote(checkin_path(league, venue), safe=""), status_code=303)
    sig = form.get("sig")
    error = None
    if not csrf_valid(request, form.get("csrf_token")):
        error = "Your form expired. Please try again."
    elif not checkin_limiter.allow(client_key(request)):
        error = "Too many attempts. Please wait a minute and try again."
    if error is None:
        try:
            team = resolve_team_choice(db, user, league.id, form.get("team_id"), form.get("new_team_name"))
            event = find_or_create_quiz_night(db, league, venue, localtime.local_today())
            record_user_attendance(db, event, user, team.id, source="checkin")
            db.commit()
            return templates.TemplateResponse(
                "checkin/success.html",
                _context(request, user, league, venue, sig, team=team, event=event),
            )
        except TeamChoiceError as exc:
            db.rollback()
            error = exc.message
        except LeagueFrozenError:
            db.rollback()
            error = "Check-in is closed: this pub's league is paused."
    mine = user_teams(db, user, league.id)
    return templates.TemplateResponse(
        "checkin/checkin.html",
        _context(request, user, league, venue, sig, error=error, my_teams=mine,
                 open_teams=claimable_teams(db, league.id, exclude_ids=[team.id for team in mine])),
        status_code=400,
    )
