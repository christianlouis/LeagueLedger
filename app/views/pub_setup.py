"""Setup wizard for a new pub (#220): ``/quizmaster/setup``.

* ``GET  /quizmaster/setup`` - the pubs to set up (admins: all, plus "new pub").
* ``POST /quizmaster/setup/pub`` - admins create a pub (and optionally name its publican).
* ``GET  /quizmaster/setup/{pub_id}`` - the checklist with the status of every step.
* ``POST /quizmaster/setup/{pub_id}/publican|league|season|trial`` - the small step forms.

Colours and logo post to the venue page's form (``/quizmaster/venue/brand``),
quizmasters are invited with the shared invitation panel; both come back here.
Progress is derived from the data (``app.pub_setup.setup_status``), never stored.
"""
import re
from datetime import date
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import admin_audit
from ..calendar_feed import public_base_url
from ..db import SessionLocal
from ..i18n import request_language, translate
from ..models import Event, League, LeagueChange, Pub, PubPublican, Season
from ..pub_setup import (
    TrialNightError,
    can_create_league,
    can_create_season,
    can_setup_pub,
    create_trial_night,
    default_league_name,
    delete_trial_night,
    house_league,
    local_today,
    setup_pubs,
    setup_status,
    setup_statuses,
)
from ..pubs import league_frozen
from ..quiz_results import DEFAULT_PLACEMENT_POINTS, placement_table, published_only
from ..seasons import SeasonValidationError, validate_season
from ..templates_config import templates
from .admin_leagues import (
    MAX_RESULT_ROUNDS,
    MAX_SCHEME_ENTRIES,
    SEASON_ERRORS,
    parse_points_scheme,
    parse_result_rounds,
    scheme_text,
)
from .admin_pubs import _find_users, _pub_values, _validate
from .quizmaster import csrf_token, csrf_valid, current_user, login_redirect

router = APIRouter()

BASE_URL = "/quizmaster/setup"
FLASH_KEY = "pub_setup_flash"
LEAGUE_NAME_MAX = 100

SCHEME_ERRORS = {
    "too_many": "At most %(max)s entries, please.",
    "negative": "Points must not be negative.",
    "increasing": "A lower place must not get more points than the place before.",
    "not_int": "Please enter whole numbers separated by commas, e.g. %(example)s.",
}


def _name_slug(name: str) -> str:
    """Slug derived from a name; empty when the name has no ASCII letter or digit.

    (``slugify`` falls back to the default league's slug, which must never be taken over.)
    """
    return re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")[:120].strip("-")


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _flash(request: Request, message: str, kind: str = "success", **params) -> None:
    request.session[FLASH_KEY] = {"message": message, "kind": kind, "params": params}


def _redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url=url, status_code=303)


def _pub_url(pub: Pub, anchor: str = "") -> str:
    return f"{BASE_URL}/{pub.id}" + (f"#{anchor}" if anchor else "")


def _to(request: Request, pub: Pub, anchor: str) -> RedirectResponse:
    """Back to one step of the checklist; a waiting message is shown inside that step.

    The browser jumps to the anchor, so a message at the top of the page would
    be out of sight.
    """
    flash = request.session.get(FLASH_KEY)
    if flash:
        request.session[FLASH_KEY] = {**flash, "anchor": anchor}
    return _redirect(_pub_url(pub, anchor))


def _forbidden(request: Request, user) -> HTMLResponse:
    return templates.TemplateResponse(
        "error.html",
        {"request": request, "user": user, "error_title": "Access denied",
         "error_message": "The setup wizard is for admins and the publicans of a pub."},
        status_code=403,
    )


def _load(request: Request, db: Session, pub_id: int):
    """``(user, pub, response)``; ``response`` is set when the caller must return it."""
    user = current_user(request, db)
    if user is None:
        return None, None, login_redirect(request)
    pub = db.get(Pub, pub_id)
    if pub is None or not can_setup_pub(db, user, pub):
        # Same answer for "no such pub" and "not your pub": nothing leaks.
        return user, None, _forbidden(request, user)
    return user, pub, None


def _default_season(today: date, lang: str) -> dict:
    end = date(today.year, 12, 31) if today.month < 10 else date(today.year + 1, 12, 31)
    year = today.year if today.month < 10 else today.year + 1
    return {"name": translate("Season %(year)s", lang) % {"year": year},
            "start_date": today.isoformat(), "end_date": end.isoformat(), "halfway_date": ""}


def _published_nights(db: Session, league: League) -> int:
    return (
        db.query(func.count(Event.id))
        .filter(Event.league_id == league.id, published_only(), Event.results.any())
        .scalar() or 0
    )


# --------------------------------------------------------------------------- #
# Overview
# --------------------------------------------------------------------------- #

@router.get("", response_class=HTMLResponse)
async def setup_home(request: Request, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if user is None:
        return login_redirect(request)
    pubs = setup_pubs(db, user)
    if not user.is_admin:
        if not pubs:
            return _forbidden(request, user)
        if len(pubs) == 1:
            return _redirect(_pub_url(pubs[0]))
    return templates.TemplateResponse("quizmaster/setup.html", {
        "request": request, "user": user,
        "rows": setup_statuses(db, pubs),
        "is_admin": bool(user.is_admin),
        "values": {"name": "", "city": "", "website": "", "publican": ""},
        "errors": {}, "csrf_token": csrf_token(request),
        "flash": request.session.pop(FLASH_KEY, None),
    })


@router.post("/pub", response_class=HTMLResponse)
async def create_pub(request: Request, db: Session = Depends(get_db)):
    """Admins only: a new pub, optionally with its publican (username or e-mail)."""
    user = current_user(request, db)
    if user is None:
        return login_redirect(request)
    if not user.is_admin:
        return _forbidden(request, user)
    form = await request.form()
    values = _pub_values(form.get("name"), "", form.get("city"), form.get("website"), True)
    publican = " ".join(str(form.get("publican") or "").split())[:100]
    errors = {}
    if not csrf_valid(request, form.get("csrf_token")):
        errors["csrf"] = translate("Your form expired. Please try again.", request_language(request))
    else:
        if not _name_slug(values["name"]):
            values["slug"] = ""
        errors = _validate(request, db, Pub, values["name"], values["slug"])
        if "slug" in errors:
            # The slug comes from the name here, so the name is what needs fixing.
            errors.pop("slug")
            errors.setdefault("name", translate("The name needs at least one letter or digit.",
                                                request_language(request)))
        if values["website"] and not values["website"].startswith(("https://", "http://")):
            errors["website"] = translate("The website must start with https://", request_language(request))
    target = None
    if publican and not errors:
        matches = _find_users(db, publican)
        if len(matches) > 1:
            errors["publican"] = translate(
                "This matches more than one account. Use the exact e-mail address instead.", request_language(request))
        elif not matches:
            errors["publican"] = translate(
                "No active account with this username or e-mail. Leave it empty and invite the publican in the next step.",
                request_language(request))
        else:
            target = matches[0]
    if errors:
        return templates.TemplateResponse("quizmaster/setup.html", {
            "request": request, "user": user, "rows": setup_statuses(db, setup_pubs(db, user)),
            "is_admin": True, "values": {**values, "publican": publican}, "errors": errors,
            "csrf_token": csrf_token(request), "flash": None,
        }, status_code=403 if "csrf" in errors else 400)
    pub = Pub(name=values["name"], slug=values["slug"], city=values["city"] or None,
              website=values["website"] or None, is_active=True)
    db.add(pub)
    try:
        db.flush()
        admin_audit.audit(db, user, admin_audit.CREATE, pub, admin_audit.created(pub))
        if target is not None:
            link = PubPublican(pub_id=pub.id, user_id=target.id, created_by=user.id)
            db.add(link)
            admin_audit.audit(db, user, admin_audit.ROLE_GRANT, link,
                              {"role": "pub_publican", "pub_id": pub.id, "user_id": target.id},
                              label=f"{target.username} @ {pub.name}")
        db.commit()
    except IntegrityError:
        db.rollback()
        _flash(request, "A pub with this name already exists. Please choose another name.", "error")
        return _redirect(BASE_URL)
    _flash(request, "Pub \"%(pub)s\" created. Next: its league.", pub=pub.name)
    return _redirect(_pub_url(pub))


# --------------------------------------------------------------------------- #
# Checklist of one pub
# --------------------------------------------------------------------------- #

def _checklist(request: Request, db: Session, user, pub: Pub, *, league_values=None, season_values=None,
               errors=None, status_code: int = 200) -> HTMLResponse:
    status = setup_status(db, pub)
    league = status.league
    lang = request_language(request)
    invite_panel = None
    if league is not None:
        from .invitations import invitation_panel

        invite_panel = invitation_panel(request, db, user, league=league, venue=pub.name,
                                        return_to=_pub_url(pub, "quizmasters"))
    brand = None
    if league is not None:
        from ..night_report import venue_brand

        brand = venue_brand(db, league.id, pub.name)
    from ..share_image import DEFAULT_ACCENT, DEFAULT_BACKGROUND, valid_color

    base = public_base_url(request)
    return templates.TemplateResponse("quizmaster/setup_pub.html", {
        "request": request, "user": user, "pub": pub, "status": status, "league": league,
        "is_admin": bool(user.is_admin), "csrf_token": csrf_token(request),
        "flash": request.session.pop(FLASH_KEY, None), "errors": errors or {},
        "league_values": league_values or {
            "name": league.name if league else default_league_name(pub, LEAGUE_NAME_MAX),
            "placement_points": scheme_text(placement_table(league)),
            "result_rounds": str(league.result_rounds) if league and league.result_rounds else "",
        },
        "rounds_max": MAX_RESULT_ROUNDS,
        "default_league_name": default_league_name(pub, LEAGUE_NAME_MAX),
        "may_create_league": league is None and can_create_league(db, user, pub),
        "may_create_season": league is not None and (status.season is None or bool(user.is_admin)),
        "published_nights": _published_nights(db, league) if league is not None else 0,
        "season_values": season_values or _default_season(local_today(), lang),
        "default_scheme": scheme_text(DEFAULT_PLACEMENT_POINTS), "scheme_max": MAX_SCHEME_ENTRIES,
        "brand": brand,
        "brand_background": (brand and valid_color(brand.background_color)) or DEFAULT_BACKGROUND,
        "brand_accent": (brand and valid_color(brand.accent_color)) or DEFAULT_ACCENT,
        "venue_url": ("/quizmaster/venue?" + urlencode({"league_id": league.id, "venue": pub.name})) if league else None,
        "poster_url": ("/checkin/poster?" + urlencode({"league_id": league.id, "venue": pub.name})) if league else None,
        "league_url": f"{base}/leagues/{league.slug}" if league else None,
        "showcase_url": f"{base}/pubs/{pub.slug}",
        "frozen": league_frozen(league),
        "invite_panel": invite_panel,
    }, status_code=status_code)


@router.get("/{pub_id:int}", response_class=HTMLResponse)
async def setup_pub(request: Request, pub_id: int, db: Session = Depends(get_db)):
    user, pub, response = _load(request, db, pub_id)
    if response is not None:
        return response
    return _checklist(request, db, user, pub)


@router.post("/{pub_id:int}/publican", response_class=HTMLResponse)
async def add_publican(request: Request, pub_id: int, db: Session = Depends(get_db)):
    """Admins name the pub's publican (an existing account); invitations go via the pub page."""
    user, pub, response = _load(request, db, pub_id)
    if response is not None:
        return response
    if not user.is_admin:
        return _forbidden(request, user)
    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")):
        _flash(request, "Your form expired. Please try again.", "error")
        return _to(request, pub, "publican")
    matches = _find_users(db, str(form.get("identifier") or ""))
    if len(matches) > 1:
        _flash(request, "This matches more than one account. Use the exact e-mail address instead.", "error")
    elif not matches:
        _flash(request, "No active account with this username or e-mail. The publican must register first.", "error")
    elif any(link.user_id == matches[0].id for link in pub.publicans):
        _flash(request, "%(user)s is already a publican of %(pub)s.", "error", user=matches[0].username, pub=pub.name)
    else:
        target = matches[0]
        link = PubPublican(pub_id=pub.id, user_id=target.id, created_by=user.id)
        db.add(link)
        try:
            admin_audit.audit(db, user, admin_audit.ROLE_GRANT, link,
                              {"role": "pub_publican", "pub_id": pub.id, "user_id": target.id},
                              label=f"{target.username} @ {pub.name}")
            db.commit()
        except IntegrityError:
            # Added at the same moment by someone else (unique pub + user).
            db.rollback()
            _flash(request, "%(user)s is already a publican of %(pub)s.", "error",
                   user=target.username, pub=pub.name)
            return _to(request, pub, "publican")
        _flash(request, "%(user)s is now a publican of %(pub)s.", user=target.username, pub=pub.name)
    return _to(request, pub, "publican")


@router.post("/{pub_id:int}/league", response_class=HTMLResponse)
async def save_league(request: Request, pub_id: int, db: Session = Depends(get_db)):
    """Create the pub's league with its points scheme, or change the scheme before the first night."""
    user, pub, response = _load(request, db, pub_id)
    if response is not None:
        return response
    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")):
        _flash(request, "Your form expired. Please try again.", "error")
        return _to(request, pub, "league")
    lang = request_language(request)
    league = house_league(db, pub)
    values = {"name": " ".join(str(form.get("name") or "").split())[:LEAGUE_NAME_MAX],
              "placement_points": " ".join(str(form.get("placement_points") or "").split())[:300],
              "result_rounds": " ".join(str(form.get("result_rounds") or "").split())[:4]}
    errors = {}
    # Rounds on the score sheet: they only shape the entry form (R1, R2 … next
    # to the total), so they may change at any time, also after the first night.
    rounds, rounds_error = parse_result_rounds(values["result_rounds"])
    if rounds_error:
        errors["result_rounds"] = translate("Please enter a whole number from 0 to %(max)s.", lang) % {
            "max": MAX_RESULT_ROUNDS}
    if league is not None and form.get("rounds_only"):
        if errors:
            values["placement_points"] = scheme_text(placement_table(league))
            return _checklist(request, db, user, pub, league_values=values, errors=errors, status_code=400)
        if rounds == league.result_rounds:
            _flash(request, "Nothing changed.")
            return _to(request, pub, "league")
        before = admin_audit.values(league)
        league.result_rounds = rounds
        changes = admin_audit.diff(before, admin_audit.values(league))
        if changes:
            admin_audit.audit(db, user, admin_audit.UPDATE, league, changes)
        db.commit()
        _flash(request, "Rounds saved.")
        return _to(request, pub, "league")
    old_scheme = placement_table(league)
    scheme, scheme_error = parse_points_scheme(values["placement_points"], current=old_scheme if league else None)
    if scheme_error:
        errors["placement_points"] = translate(SCHEME_ERRORS.get(scheme_error, SCHEME_ERRORS["not_int"]), lang) % {
            "max": MAX_SCHEME_ENTRIES, "example": scheme_text(DEFAULT_PLACEMENT_POINTS)}
    new_scheme = scheme if scheme is not None else list(DEFAULT_PLACEMENT_POINTS)

    if league is None:
        if not can_create_league(db, user, pub):
            _flash(request, "This pub already had a league or is paused. Ask an admin to set up its league.",
                   "error")
            return _to(request, pub, "league")
        if not user.is_admin:
            # Publicans get the default name; admins may choose another one.
            values["name"] = default_league_name(pub, LEAGUE_NAME_MAX)
        name = values["name"]
        slug = _name_slug(name)
        if len(name) < 2:
            errors["name"] = translate("Please enter a name (at least 2 characters).", lang)
        elif not slug:
            errors["name"] = translate("The name needs at least one letter or digit.", lang)
        elif db.query(League.id).filter(
                or_(func.lower(League.name) == name.casefold(), League.slug == slug)).first() is not None:
            errors["name"] = translate("A league with this name already exists. Please choose another name.", lang)
        if errors:
            return _checklist(request, db, user, pub, league_values=values, errors=errors, status_code=400)
        league = League(name=name, slug=slug, publisher_name=pub.name[:100], is_active=True, pub_id=pub.id,
                        result_rounds=rounds,
                        placement_points=None if new_scheme == DEFAULT_PLACEMENT_POINTS else new_scheme)
        db.add(league)
        try:
            db.flush()
            admin_audit.audit(db, user, admin_audit.CREATE, league, admin_audit.created(league))
            db.commit()
        except IntegrityError:
            db.rollback()
            errors["name"] = translate("A league with this name already exists. Please choose another name.", lang)
            return _checklist(request, db, user, pub, league_values=values, errors=errors, status_code=400)
        _flash(request, "League \"%(league)s\" created. Next: colours and logo.", league=league.name)
        return _to(request, pub, "brand")

    # Existing league: only the points scheme, and only before the first published
    # night (later changes rewrite past tables; that stays on the admin league page).
    if errors:
        return _checklist(request, db, user, pub, league_values=values, errors=errors, status_code=400)
    if new_scheme == old_scheme and rounds == league.result_rounds:
        _flash(request, "Nothing changed.")
        return _to(request, pub, "league")
    if new_scheme == old_scheme:
        before = admin_audit.values(league)
        league.result_rounds = rounds
        changes = admin_audit.diff(before, admin_audit.values(league))
        if changes:
            admin_audit.audit(db, user, admin_audit.UPDATE, league, changes)
        db.commit()
        _flash(request, "Rounds saved.")
        return _to(request, pub, "league")
    if _published_nights(db, league):
        _flash(request, "The league already has nights. Ask an admin to change its points.", "error")
        return _to(request, pub, "league")
    import json

    before = admin_audit.values(league)
    league.placement_points = None if new_scheme == DEFAULT_PLACEMENT_POINTS else new_scheme
    league.result_rounds = rounds
    db.add(LeagueChange(league_id=league.id, user_id=user.id, field="placement_points",
                        old_value=json.dumps(old_scheme), new_value=json.dumps(new_scheme), affected_nights=0))
    changes = admin_audit.diff(before, admin_audit.values(league))
    if changes:
        admin_audit.audit(db, user, admin_audit.UPDATE, league, changes)
    db.commit()
    _flash(request, "Points saved.")
    return _to(request, pub, "league")


@router.post("/{pub_id:int}/season", response_class=HTMLResponse)
async def create_season(request: Request, pub_id: int, db: Session = Depends(get_db)):
    user, pub, response = _load(request, db, pub_id)
    if response is not None:
        return response
    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")):
        _flash(request, "Your form expired. Please try again.", "error")
        return _to(request, pub, "season")
    league = house_league(db, pub)
    if league is None:
        _flash(request, "Create the league first.", "error")
        return _to(request, pub, "league")
    if not can_create_season(db, user, league, local_today()):
        _flash(request, "The league already has a running or upcoming season. Ask an admin for another one.",
               "error")
        return _to(request, pub, "season")
    values = {key: str(form.get(key) or "").strip()[:100] for key in ("name", "start_date", "end_date", "halfway_date")}
    values["name"] = " ".join(values["name"].split())

    def day(value):
        try:
            return date.fromisoformat(value) if value else None
        except ValueError:
            return None

    start, end, half = day(values["start_date"]), day(values["end_date"]), day(values["halfway_date"])
    try:
        validate_season(values["name"], start, end, half)
    except SeasonValidationError as exc:
        message = translate(SEASON_ERRORS.get(str(exc), "Invalid season."), request_language(request))
        return _checklist(request, db, user, pub, season_values=values, errors={"season": message}, status_code=400)
    season = Season(league_id=league.id, name=values["name"], start_date=start, end_date=end, halfway_date=half)
    db.add(season)
    try:
        db.flush()
        admin_audit.audit(db, user, admin_audit.CREATE, season, admin_audit.created(season))
        db.commit()
    except IntegrityError:
        db.rollback()
        message = translate("This league already has a season with that name.", request_language(request))
        return _checklist(request, db, user, pub, season_values=values, errors={"season": message}, status_code=400)
    _flash(request, "Season \"%(season)s\" saved.", season=season.name)
    return _to(request, pub, "quizmasters")


@router.post("/{pub_id:int}/trial", response_class=HTMLResponse)
async def create_trial(request: Request, pub_id: int, db: Session = Depends(get_db)):
    user, pub, response = _load(request, db, pub_id)
    if response is not None:
        return response
    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")):
        _flash(request, "Your form expired. Please try again.", "error")
        return _to(request, pub, "trial")
    league = house_league(db, pub)
    if league is None:
        _flash(request, "Create the league first.", "error")
        return _to(request, pub, "league")
    if league_frozen(league):
        _flash(request, "This pub's league is paused, so no nights can be created.", "error")
        return _to(request, pub, "trial")
    event = create_trial_night(db, league, pub.name, user, translate("Trial night", request_language(request)))
    db.commit()
    return _redirect(f"/quizmaster/events/{event.id}/edit")


@router.post("/{pub_id:int}/trial/{event_id:int}/delete", response_class=HTMLResponse)
async def delete_trial(request: Request, pub_id: int, event_id: int, db: Session = Depends(get_db)):
    user, pub, response = _load(request, db, pub_id)
    if response is not None:
        return response
    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")):
        _flash(request, "Your form expired. Please try again.", "error")
        return _to(request, pub, "trial")
    league = house_league(db, pub)
    event = db.get(Event, event_id)
    if event is None or league is None or event.league_id != league.id:
        _flash(request, "This trial night no longer exists.", "error")
        return _to(request, pub, "trial")
    try:
        removed = delete_trial_night(db, event, user)
        db.commit()
    except TrialNightError as exc:
        db.rollback()
        message = ("Players checked in or codes are bound to this night, so it cannot be deleted."
                   if str(exc) == "in_use" else "Only an unpublished trial night can be deleted.")
        _flash(request, message, "error")
        return _to(request, pub, "trial")
    except IntegrityError:
        db.rollback()
        _flash(request, "The trial night is still in use and could not be deleted. Please try again later.",
               "error")
        return _to(request, pub, "trial")
    _flash(request, "Trial night deleted (%(teams)s trial teams removed).", teams=len(removed))
    return _to(request, pub, "trial")
