#!/usr/bin/env python3
"""Season plan for quizmasters and publicans: quiz nights in advance (issue #213).

* ``GET  /quizmaster/schedule`` - planned nights of a league and the series form.
* ``POST /quizmaster/schedule/series`` - plan a night every N days.
* ``POST /quizmaster/schedule/{event_id}/move|cancel|restore`` - change one night.
* ``POST /quizmaster/schedule/{event_id}/news`` - short message to the teams of
  one night (wallet pass + Web Push), e.g. a short-notice cancellation.

Rights are those for entering results at the venue (``can_enter_results``):
quizmasters with a grant for the venue (or the whole league), the venue's
publicans and admins.
"""
from datetime import date, datetime, time
from typing import List, Optional
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask

from .. import admin_audit, localtime, night_signups
from ..calendar_feed import public_base_url
from ..db import SessionLocal
from ..i18n import request_language, translate
from ..models import Event, League
from ..quiz_results import STATUS_PLANNED, can_enter_results, quizmaster_scopes
from ..schedule import (
    DEFAULT_INTERVAL_DAYS,
    DEFAULT_START_TIME,
    MAX_INTERVAL_DAYS,
    MAX_SERIES_NIGHTS,
    NAME_MAX,
    QUIZMASTER_MAX,
    VENUE_MAX,
    ScheduleError,
    cancel_night,
    clean_quiz_set,
    clean_quizmaster,
    move_night,
    plan_series,
    rename_venue,
    restore_night,
    series_dates,
    teams_who_played,
    upcoming_nights,
)
from ..seasons import current_season
from ..templates_config import templates
from ..winner_cards import can_print_winner_cards
from .quizmaster import csrf_token, csrf_valid, current_user, login_redirect

router = APIRouter()

LIST_LIMIT = 200

MESSAGES = {
    "planned": "%(created)s quiz nights planned.",
    "planned_skipped": "%(created)s quiz nights planned, %(skipped)s dates skipped because a night already exists.",
    "moved": "Quiz night saved.",
    "cancelled": "Quiz night cancelled.",
    "restored": "Quiz night restored.",
    "renamed": "Venue renamed on %(created)s quiz nights.",
    "news_sent": "Message sent to the teams.",
}
ERRORS = {
    "csrf": "Your form expired. Please try again.",
    "not_allowed": "You may not plan nights for this league and venue.",
    "missing_venue": "Please enter the venue.",
    "missing_name": "Please enter a name for the quiz nights.",
    "invalid_date": "Please enter a valid date.",
    "invalid_time": "Please enter a valid time (HH:MM).",
    "in_past": "The first date must not be in the past.",
    "invalid_interval": "The interval must be between 1 and %(max)s days.",
    "missing_end": "Please enter an end date or the number of dates.",
    "invalid_count": "Please plan between 1 and %(max)s dates.",
    "end_before_start": "The end date is before the first date.",
    "too_long": "Please plan at most three years ahead.",
    "too_many": "That would be more than %(max)s dates. Please choose a shorter period or a longer interval.",
    "not_changeable": "Only planned nights without results can be changed.",
    "date_taken": "There is already a quiz night at this venue on that day.",
    "has_checkins": "Players have already checked in for this night, so it cannot be cancelled.",
    "has_bookings": "Tables are booked for this night. Cancel the bookings on the table booking page first.",
    "has_checkins_move": "Players have already checked in for this night, so only its time can be changed, not its day.",
    "past_night": "This night is in the past and can no longer be restored.",
    "venue_collision": "Some nights fall on a day that already has a night under the new name. Cancel the duplicates first.",
    "news_empty": "Please write a message.",
    "news_limit": "You have already sent %(max)s messages for this night today.",
    "frozen": "This pub's league is paused because its subscription ended. Existing nights stay visible, but no new nights can be planned.",
}


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _parse_date(value: Optional[str]) -> Optional[date]:
    try:
        return datetime.strptime((value or "").strip(), "%Y-%m-%d").date()
    except ValueError:
        return None


def _parse_time(value: Optional[str]) -> Optional[time]:
    try:
        return datetime.strptime((value or "").strip(), "%H:%M").time()
    except ValueError:
        return None


def _parse_int(value: Optional[str]) -> Optional[int]:
    try:
        return int((value or "").strip())
    except ValueError:
        return None


def _selected_scope(scopes, league_id: Optional[int]):
    """The requested league, else the first league that belongs to a pub.

    Admins see every league (including "Default League"); opening the plan on a
    pub's league avoids planning nights in a league nobody plays.
    """
    if not scopes:
        return None
    chosen = next((s for s in scopes if s.league.id == league_id), None)
    if chosen is not None:
        return chosen
    return next((s for s in scopes if getattr(s.league, "pub", None) is not None), scopes[0])


def _visible_nights(db: Session, scope) -> List[Event]:
    nights = upcoming_nights(db, scope.league.id, limit=LIST_LIMIT, include_cancelled=True)
    if scope.all_venues:
        return nights
    allowed = {" ".join(v.split()).casefold() for v in scope.venues}
    return [night for night in nights if " ".join((night.location or "").split()).casefold() in allowed]


def _pub_venue(scope) -> str:
    """The pub's name: the venue name its showcase, publicans and posters match."""
    pub = getattr(scope.league, "pub", None) if scope else None
    return pub.name if pub is not None else ""


def _league_venues(db: Session, scope) -> List[str]:
    """Distinct venue names used by the league's nights (for the rename form)."""
    if scope is None or not scope.all_venues:
        return []
    rows = (db.query(Event.location)
            .filter(Event.league_id == scope.league.id, Event.location.isnot(None), Event.location != "")
            .distinct().all())
    by_key = {}
    for (location,) in rows:
        by_key.setdefault(" ".join(location.split()).casefold(), location)
    return sorted(by_key.values(), key=str.casefold)


def _default_values(db: Session, scope, lang: str = "de") -> dict:
    season = current_season(db, scope.league.id) if scope else None
    until = season.end_date if season is not None and season.end_date >= localtime.local_today() else None
    return {
        "venue": _pub_venue(scope) or (scope.venues[0] if scope and scope.venues else ""),
        "name": translate("Quiz night", lang),
        "start_date": localtime.local_today().isoformat(),
        "start_time": DEFAULT_START_TIME.strftime("%H:%M"),
        "interval_days": str(DEFAULT_INTERVAL_DAYS),
        "until": until.isoformat() if until else "",
        "count": "",
        "quizmaster": "",
    }


def _page(request: Request, db: Session, user, scopes, league_id: Optional[int], *, values=None,
          error=None, error_params=None, status_code=200):
    scope = _selected_scope(scopes, league_id)
    params = request.query_params
    done = params.get("done")
    message, message_params = None, {}
    if done in MESSAGES:
        message = MESSAGES[done]
        message_params = {"created": _parse_int(params.get("created")) or 0,
                          "skipped": _parse_int(params.get("skipped")) or 0}
    base = public_base_url(request)
    nights = _visible_nights(db, scope) if scope else []
    played_by = {night.id: teams_who_played(db, night.league_id, night.quiz_set)
                 for night in nights if night.quiz_set and night.status == STATUS_PLANNED}
    return templates.TemplateResponse(
        "quizmaster/schedule.html",
        {
            "request": request,
            "user": user,
            "scopes": scopes,
            "scope": scope,
            "nights": nights,
            "played_by": {key: value for key, value in played_by.items() if value},
            "values": values or _default_values(db, scope, request_language(request)),
            "message": message,
            "message_params": message_params,
            "error": error,
            "error_params": error_params or {},
            "csrf_token": csrf_token(request),
            "can_print_cards": {night.id: can_print_winner_cards(db, user, night)
                                for night in nights if night.status == STATUS_PLANNED},
            "status_planned": STATUS_PLANNED,
            "signups": night_signups.signups_by_event(
                db, [night.id for night in nights if night.status == STATUS_PLANNED]),
            "news_max": night_signups.NEWS_MAX,
            "feed_url": f"{base}/leagues/{scope.league.slug}/calendar.ics" if scope else None,
            "max_interval": MAX_INTERVAL_DAYS,
            "max_nights": MAX_SERIES_NIGHTS,
            "name_max": NAME_MAX,
            "venue_max": VENUE_MAX,
            "pub_venue": _pub_venue(scope),
            "league_venues": _league_venues(db, scope),
        },
        status_code=status_code,
    )


def _redirect(league_id: int, done: str, **extra) -> RedirectResponse:
    query = urlencode({"league_id": league_id, "done": done, **extra})
    return RedirectResponse(url=f"/quizmaster/schedule?{query}", status_code=303)


def _error_params(code: str) -> dict:
    if code == "news_limit":
        return {"max": night_signups.NIGHT_NEWS_PER_DAY}
    return {"max": MAX_SERIES_NIGHTS if code in ("invalid_count", "too_many") else MAX_INTERVAL_DAYS}


@router.get("", response_class=HTMLResponse)
async def schedule_page(request: Request, league_id: Optional[int] = None, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return login_redirect(request)
    scopes = quizmaster_scopes(db, user)
    if not scopes:
        return RedirectResponse(url="/quizmaster/", status_code=303)
    return _page(request, db, user, scopes, league_id)


@router.post("/series", response_class=HTMLResponse)
async def create_series(request: Request, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return login_redirect(request)
    scopes = quizmaster_scopes(db, user)
    if not scopes:
        return RedirectResponse(url="/quizmaster/", status_code=303)
    form = await request.form()
    league_id = _parse_int(form.get("league_id"))
    values = {
        "venue": " ".join((form.get("venue") or "").split())[:VENUE_MAX],
        "name": " ".join((form.get("name") or "").split())[:NAME_MAX],
        "start_date": (form.get("start_date") or "").strip()[:10],
        "start_time": (form.get("start_time") or "").strip()[:5],
        "interval_days": (form.get("interval_days") or "").strip()[:4],
        "until": (form.get("until") or "").strip()[:10],
        "count": (form.get("count") or "").strip()[:4],
        "quizmaster": " ".join((form.get("quizmaster") or "").split())[:QUIZMASTER_MAX],
    }

    def fail(code: str, status_code: int = 400):
        return _page(request, db, user, scopes, league_id, values=values, error=ERRORS[code],
                     error_params=_error_params(code), status_code=status_code)

    if not csrf_valid(request, form.get("csrf_token")):
        return fail("csrf", 403)
    league = db.get(League, league_id) if league_id else None
    if league is not None and league.pub is not None:
        # A pub's league plays at the pub: its nights carry the pub's name, which
        # the showcase, publicans and posters match. No free text, not even for admins.
        values["venue"] = league.pub.name
    if not values["venue"]:
        return fail("missing_venue")
    if league is None or not can_enter_results(db, user, league.id, values["venue"]):
        return fail("not_allowed", 403)
    start = _parse_date(values["start_date"])
    if start is None:
        return fail("invalid_date")
    if start < localtime.local_today():
        return fail("in_past")
    start_time = _parse_time(values["start_time"])
    if start_time is None:
        return fail("invalid_time")
    until = _parse_date(values["until"]) if values["until"] else None
    if values["until"] and until is None:
        return fail("invalid_date")
    count = _parse_int(values["count"]) if values["count"] else None
    if values["count"] and count is None:
        return fail("invalid_count")
    interval = _parse_int(values["interval_days"])
    try:
        days = series_dates(start, interval, until=until, count=count)
        result = plan_series(db, league, values["venue"], days, start_time, values["name"],
                             quizmaster=values["quizmaster"])
    except ScheduleError as exc:
        db.rollback()
        return fail(str(exc))
    db.commit()
    done = "planned_skipped" if result.skipped else "planned"
    return _redirect(league.id, done, created=len(result.created), skipped=len(result.skipped))


@router.post("/rename-venue", response_class=HTMLResponse)
async def rename_venue_action(request: Request, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return login_redirect(request)
    scopes = quizmaster_scopes(db, user)
    if not scopes:
        return RedirectResponse(url="/quizmaster/", status_code=303)
    form = await request.form()
    league_id = _parse_int(form.get("league_id"))
    old = " ".join((form.get("old_venue") or "").split())[:VENUE_MAX]
    new = " ".join((form.get("new_venue") or "").split())[:VENUE_MAX]

    def fail(code: str, status_code: int = 400):
        return _page(request, db, user, scopes, league_id, error=ERRORS[code],
                     error_params=_error_params(code), status_code=status_code)

    if not csrf_valid(request, form.get("csrf_token")):
        return fail("csrf", 403)
    if not old or not new:
        return fail("missing_venue")
    scope = _selected_scope(scopes, league_id)
    # League-wide quizmasters and admins only: a venue's own quizmaster could otherwise
    # move nights into a venue they do not run.
    if (scope is None or scope.league.id != league_id or not scope.all_venues
            or not can_enter_results(db, user, league_id, old) or not can_enter_results(db, user, league_id, new)):
        return fail("not_allowed", 403)
    try:
        count = rename_venue(db, league_id, old, new)
    except ScheduleError as exc:
        db.rollback()
        return fail(str(exc), 409)
    admin_audit.audit(db, user, admin_audit.RENAME, scope.league, {"venue": [old, new], "nights": count},
                      label=f"{scope.league.name} / {old}")
    db.commit()
    return _redirect(league_id, "renamed", created=count)


async def _night_action(request: Request, db: Session, event_id: int, action: str):
    user = current_user(request, db)
    if not user:
        return login_redirect(request)
    scopes = quizmaster_scopes(db, user)
    event = db.get(Event, event_id)
    # Unknown nights and nights of other venues look the same: no probing.
    if event is None or not scopes or not can_enter_results(db, user, event.league_id, event.location or ""):
        return RedirectResponse(url="/quizmaster/schedule", status_code=303)
    form = await request.form()

    def fail(code: str, status_code: int = 400):
        return _page(request, db, user, scopes, event.league_id, error=ERRORS[code],
                     error_params=_error_params(code), status_code=status_code)

    if not csrf_valid(request, form.get("csrf_token")):
        return fail("csrf", 403)
    news = None
    try:
        if action == "news":
            if event.status != STATUS_PLANNED:
                return fail("not_changeable", 409)
            if not night_signups.clean_text(form.get("text")):
                return fail("news_empty")
            news = night_signups.post_night_news(db, event, user, form.get("text"),
                                                 signed_only=form.get("audience") != "league")
            if news is None:
                return fail("news_limit", 429)
            done = "news_sent"
        elif action == "move":
            day = _parse_date(form.get("date"))
            if day is None:
                return fail("invalid_date")
            if day < localtime.local_today():
                return fail("in_past")
            start_time = _parse_time(form.get("time"))
            if start_time is None:
                return fail("invalid_time")
            move_night(db, event, day, start_time)
            if "quizmaster" in form:
                event.quizmaster_name = clean_quizmaster(form.get("quizmaster"))
            if "quiz_set" in form:
                event.quiz_set = clean_quiz_set(form.get("quiz_set"))
            done = "moved"
        elif action == "cancel":
            cancel_night(db, event)
            news = night_signups.note_cancellation(db, event, user)
            done = "cancelled"
        else:
            restore_night(db, event)
            done = "restored"
    except ScheduleError as exc:
        db.rollback()
        return fail(str(exc), 409)
    db.commit()
    response = _redirect(event.league_id, done)
    if news is not None:
        response.background = BackgroundTask(night_signups.push_news_later, news.id)
    return response


@router.post("/{event_id}/news", response_class=HTMLResponse)
async def night_news(request: Request, event_id: int, db: Session = Depends(get_db)):
    return await _night_action(request, db, event_id, "news")


@router.post("/{event_id}/move", response_class=HTMLResponse)
async def move(request: Request, event_id: int, db: Session = Depends(get_db)):
    return await _night_action(request, db, event_id, "move")


@router.post("/{event_id}/cancel", response_class=HTMLResponse)
async def cancel(request: Request, event_id: int, db: Session = Depends(get_db)):
    return await _night_action(request, db, event_id, "cancel")


@router.post("/{event_id}/restore", response_class=HTMLResponse)
async def restore(request: Request, event_id: int, db: Session = Depends(get_db)):
    return await _night_action(request, db, event_id, "restore")
