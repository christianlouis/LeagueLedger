#!/usr/bin/env python3
"""Manual quiz result entry for quizmasters who do not use Quizarium (issue #187)."""
import re
import secrets
from datetime import date, datetime, timedelta
from typing import List, Optional

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload, selectinload

from .. import admin_audit, score_sheet_scan
from ..calendar_feed import public_base_url
from ..certificates import KINDS as CERT_KINDS
from ..certificates import PLACE_TITLES as CERT_PLACE_TITLES
from ..certificates import (
    CertificateContext,
    can_download_certificates,
    certificate_set,
    certificate_sets,
    render_certificates_pdf,
)
from ..certificates import file_name as certificate_file_name
from ..csv_export import can_export_league, can_export_night
from ..db import SessionLocal
from ..i18n import request_language, translate
from ..models import (
    Event,
    EventChange,
    EventResult,
    League,
    LeagueQuizmaster,
    QRCode,
    Season,
    Team,
    User,
    VenueBrand,
    VenuePublican,
)
from ..night_report import night_card, night_rows, venue_brand
from ..players import event_team_players, parse_player_names
from ..pubs import league_frozen
from ..quiz_results import (
    MANUAL_SOURCE,
    STATUS_DRAFT,
    STATUS_PUBLISHED,
    TRIAL_TEAMS_ACTION,
    ResultRow,
    ResultValidationError,
    can_edit_event,
    can_enter_results,
    can_merge_teams,
    find_quiz_night,
    is_publican,
    is_quizmaster,
    is_trial_night,
    league_venues,
    normalize_venue,
    not_trial_night,
    quizmaster_scopes,
    record_change,
    refresh_night_key,
    replace_results,
    visible_events_query,
)
from ..schedule import clean_quiz_set
from ..seasons import league_seasons, resolve_season
from ..share_image import (
    DEFAULT_ACCENT,
    DEFAULT_BACKGROUND,
    Brand,
    NightCard,
    format_points,
    normalize_logo,
    render_night,
    valid_color,
)
from ..sheet_codes import night_checkins, parse_codes
from ..showcase import can_post_for_pub
from ..team_merge import SIMILARITY_THRESHOLD, TeamMergeError, find_by_alias, merge_teams, similar_teams, similarity
from ..templates_config import templates
from ..utils.uploads import declared_body_size
from ..winner_cards import (
    PRIZE_TITLES,
    bound_cards,
    can_manage_winner_cards,
    can_print_winner_cards,
    card_warnings,
    ensure_winner_cards,
    render_cards_pdf,
    reset_card,
    sync_card_expiry,
)

router = APIRouter()

DEFAULT_ROWS = 8
MAX_RESULT_ROUNDS = 12


def league_rounds(league: Optional[League]) -> int:
    """Rounds on the league's score sheet (0 = only a total per team)."""
    try:
        rounds = int(getattr(league, "result_rounds", None) or 0)
    except (TypeError, ValueError):
        return 0
    return max(0, min(rounds, MAX_RESULT_ROUNDS))


def event_rounds(event: Optional[Event], league: Optional[League]) -> int:
    """Rounds for the form: a saved night keeps its own layout, so changing the
    league setting later neither breaks the sum check nor drops round scores."""
    if event is not None and event.id is not None:
        saved = [len(r.round_scores) for r in event.results if r.round_scores]
        if saved:
            return max(0, min(max(saved), MAX_RESULT_ROUNDS))
    return league_rounds(league)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _is_quizmaster_global(user_id) -> bool:
    """Template helper used by base.html to show the quizmaster menu entry."""
    if not user_id:
        return False
    db = SessionLocal()
    try:
        return is_quizmaster(db, db.get(User, user_id))
    except Exception:
        return False
    finally:
        db.close()


templates.env.globals["is_quizmaster"] = _is_quizmaster_global


def current_user(request: Request, db: Session) -> Optional[User]:
    user_id = request.session.get("user_id")
    if not user_id:
        return None
    return db.query(User).filter(User.id == user_id).first()


CSRF_SESSION_KEY = "quizmaster_csrf"


def csrf_token(request: Request) -> str:
    token = request.session.get(CSRF_SESSION_KEY)
    if not token:
        token = secrets.token_urlsafe(32)
        request.session[CSRF_SESSION_KEY] = token
    return token


def csrf_valid(request: Request, submitted: Optional[str]) -> bool:
    expected = request.session.get(CSRF_SESSION_KEY)
    return bool(expected and submitted and secrets.compare_digest(expected, submitted))


def login_redirect(request: Request) -> RedirectResponse:
    return RedirectResponse(url=f"/auth/login?next={request.url.path}", status_code=303)


def _parse_float(value: str) -> Optional[float]:
    value = (value or "").strip().replace(",", ".")
    if not value:
        return None
    return float(value)


def parse_rows(form, rounds: int = 0) -> List[dict]:
    names = form.getlist("team_name")
    points = form.getlist("points")
    players = form.getlist("players")
    tiebreaks = form.getlist("tiebreak")
    codes = form.getlist("sheet_codes")
    scan_flags = form.getlist("scan_flags")
    round_columns = [form.getlist(f"round_{number}") for number in range(1, rounds + 1)]

    def pick(values, index):
        return (values[index] if index < len(values) else "") or ""

    rows = []
    for index, name in enumerate(names):
        rows.append({
            "team_name": (name or "").strip(),
            "points": pick(points, index).strip(),
            "players": pick(players, index).strip(),
            "tiebreak": pick(tiebreaks, index).strip(),
            "codes": pick(codes, index).strip()[:40],
            "rounds": [pick(column, index).strip() for column in round_columns],
            # Fields a score sheet photo could not read reliably (issue #223).
            "flags": score_sheet_scan.flags_from_form(pick(scan_flags, index)),
        })
    return rows


def merge_sheet_rows(rows: List[dict]) -> List[dict]:
    """One team on two answer-sheet sets: "Team ABC played on HTZ and MGX".

    A team that got a replacement set shows up twice on the score sheet, once
    per sheet code. Rows with the same team name are merged when they hold
    round scores: each round may only be filled on one of them (else the
    quizmaster has to look again), the total is added up from the rounds,
    codes and players are joined. Rows with only a total stay separate and
    are reported as a team listed twice.
    """
    groups: dict = {}
    order: List[str] = []
    for row in rows:
        name = " ".join((row.get("team_name") or "").split())
        key = name.casefold() if name else f"#row{len(order)}"
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(row)
    merged = []
    for key in order:
        group = groups[key]
        if len(group) == 1 or not all(any(value.strip() for value in (row.get("rounds") or [])) for row in group):
            merged.extend(group)
            continue
        name = " ".join(group[0]["team_name"].split())
        rounds = []
        for number in range(len(group[0].get("rounds") or [])):
            filled = [row["rounds"][number] for row in group if row["rounds"][number].strip()]
            if len(filled) > 1:
                raise ResultValidationError(f"round_conflict:{name} (R{number + 1})")
            rounds.append(filled[0] if filled else "")
        for row in group:
            # A total typed on one sheet must still match that sheet's rounds.
            try:
                typed = _parse_float(row.get("points") or "")
                parts = [_parse_float(value) for value in row["rounds"]]
            except ValueError as err:
                raise ResultValidationError(f"invalid_number:{name}") from err
            if typed is not None and abs(typed - sum(value or 0 for value in parts)) > 1e-6:
                raise ResultValidationError(f"sum_mismatch:{name}")
        tiebreaks = {row.get("tiebreak", "").strip() for row in group} - {""}
        if len(tiebreaks) > 1:
            raise ResultValidationError(f"tiebreak_conflict:{name}")
        players = ", ".join(row.get("players", "").strip() for row in group if row.get("players", "").strip())
        codes = " ".join(row.get("codes", "").strip() for row in group if row.get("codes", "").strip())
        flags = sorted({flag for row in group for flag in (row.get("flags") or [])})
        merged.append({**group[0], "team_name": name, "points": "", "rounds": rounds, "players": players,
                       "tiebreak": next(iter(tiebreaks), ""), "codes": codes, "flags": flags})
    return merged


def rows_to_results(rows: List[dict]) -> List[ResultRow]:
    results = []
    for row in rows:
        rounds = row.get("rounds") or []
        typed = [row.get("points") or "", row.get("tiebreak") or "", *rounds]
        if not row["team_name"]:
            if any(value.strip() for value in typed):
                raise ResultValidationError("missing_team_name")
            continue
        try:
            points = _parse_float(row.get("points") or "")
            tiebreak = _parse_float(row.get("tiebreak") or "")
            round_scores = [_parse_float(value) for value in rounds] if rounds else None
        except ValueError as err:
            raise ResultValidationError(f"invalid_number:{row['team_name']}") from err
        results.append(ResultRow(team_name=row["team_name"], points=points,
                                 players=parse_player_names(row.get("players", "")),
                                 round_scores=round_scores, tiebreak=tiebreak,
                                 sheet_codes=parse_codes(row.get("codes", ""))))
    return results


ERROR_MESSAGES = {
    "no_results": "Please enter at least one team with points.",
    "missing_points": "Points are missing for team %(team)s.",
    "negative_points": "Points must not be negative (%(team)s).",
    "invalid_number": "Please enter numbers only for points (%(team)s).",
    "duplicate_team": "Team %(team)s is listed twice.",
    "sum_mismatch": "The rounds of team %(team)s do not add up to the total. Check the score sheet or leave the total empty.",
    "negative_tiebreak": "The estimate deviation must not be negative (%(team)s).",
    "missing_team_name": "A row has points but no team name.",
    "not_allowed": "You are not a quizmaster for this league and venue.",
    "missing_venue": "Please enter the venue.",
    "missing_name": "Please give the quiz night a name.",
    "invalid_date": "Please enter a valid date.",
    "csrf": "Your form expired. Please check the entries and save again.",
    "frozen": "This pub's league is paused because its subscription ended. Existing nights stay visible, but no new nights can be entered.",
    "round_conflict": "Team %(team)s has points for the same round on two answer-sheet codes. Check the slips.",
    "tiebreak_conflict": "Team %(team)s has two different estimates. Keep only one.",
    "invalid_code": "%(team)s is not an answer-sheet code (2 to 6 letters or digits, e.g. PZX).",
    "too_many_codes": "Too many answer-sheet codes in one row (%(team)s).",
    "code_twice": "The answer-sheet code %(team)s is listed for two teams.",
}


def error_message(code: str):
    key, _, team = code.partition(":")
    return ERROR_MESSAGES.get(key, ERROR_MESSAGES["no_results"]), {"team": team}


def lookalike_warnings(db: Session, league_id: Optional[int], rows: List[dict]) -> List[dict]:
    """New team names that look like an existing team ("Meintest Du ...?")."""
    if not league_id:
        return []
    warnings = []
    for row in rows:
        name = " ".join((row.get("team_name") or "").split())
        if not name:
            continue
        exact = db.query(Team).filter(Team.league_id == league_id, func.lower(Team.name) == name.lower()).first()
        if exact is not None or find_by_alias(db, league_id, name) is not None:
            continue
        matches = similar_teams(db, league_id, name)
        if matches:
            warnings.append({"name": name, "matches": [team.name for team in matches]})
    return warnings


def _form_context(request, db, user, scopes, *, event=None, values=None, rows=None, errors=None,
                  warnings=None, scan=None, scan_error=None):
    values = values or {}
    league_id = values.get("league_id") or (scopes[0].league.id if scopes else None)
    selected_scope = next((s for s in scopes if s.league.id == league_id), scopes[0] if scopes else None)
    teams = []
    if selected_scope:
        teams = (
            db.query(Team)
            .filter(Team.league_id == selected_scope.league.id, Team.is_active != False)
            .order_by(Team.name)
            .all()
        )
    rounds = event_rounds(event, event.league if event is not None
                          else (selected_scope.league if selected_scope else None))
    rows = list(rows or [])
    while len(rows) < DEFAULT_ROWS:
        rows.append({"team_name": "", "points": ""})
    for row in rows:
        typed = list(row.get("rounds") or [])
        row["rounds"] = (typed + [""] * rounds)[:rounds]
    return {
        "rounds": rounds,
        "request": request,
        "user": user,
        "scopes": scopes,
        "selected_scope": selected_scope,
        "teams": teams,
        "values": values,
        "rows": rows,
        "errors": errors or [],
        "warnings": warnings or [],
        "event": event,
        "is_trial": is_trial_night(event),
        "changes": (
            db.query(EventChange).filter(EventChange.event_id == event.id,
                                         EventChange.action != TRIAL_TEAMS_ACTION)
            .order_by(EventChange.created_at.desc(), EventChange.id.desc()).limit(20).all()
            if event is not None and event.id else []
        ),
        "csrf_token": csrf_token(request),
        "scan_enabled": score_sheet_scan.scan_enabled(),
        "scan_action": (f"/quizmaster/events/{event.id}/scan" if event is not None and event.id
                        else "/quizmaster/results/scan"),
        "scan": scan,
        "scan_error": scan_error,
        # Players who scanned a team card tonight, by answer-sheet code (app.sheet_codes).
        "sheet_checkins": night_checkins(db, event if event is not None
                                         else _night_of_form(db, user, selected_scope, values)),
    }


def _night_of_form(db: Session, user: User, scope, values: dict) -> Optional[Event]:
    """The night the new-results form will fill (opened by check-ins), if it exists yet.

    Only for a venue this quizmaster may enter: check-in names stay inside the venue.
    """
    if scope is None or not values.get("venue") or not can_enter_results(db, user, scope.league.id, values["venue"]):
        return None
    try:
        day = datetime.strptime(values.get("event_date") or "", "%Y-%m-%d").date()
    except ValueError:
        return None
    return find_quiz_night(db, scope.league.id, values["venue"], day, manual_only=False)


def _default_values(user: User, scopes, league_id: Optional[int], db: Optional[Session] = None,
                    lang: str = "de") -> dict:
    """Start values of an empty results form: straight to typing points.

    Without an explicit league the form opens on the league of the user's last
    night. The venue is the user's only/first venue; with rights for every venue
    it is the venue of the league's last night, else the name of the league's pub.
    """
    scope = next((s for s in scopes if s.league.id == league_id), None)
    if scope is None and db is not None and len(scopes) > 1:
        last_night = (
            db.query(Event.league_id).filter(Event.league_id.in_([s.league.id for s in scopes]))
            .order_by(Event.event_date.desc(), Event.id.desc())
        )
        # The user's own last night first; without one, the last night of any of their leagues.
        last_league_id = (last_night.filter(Event.quizmaster_id == user.id).limit(1).scalar()
                          or last_night.limit(1).scalar())
        scope = next((s for s in scopes if s.league.id == last_league_id), None)
    if scope is None:
        scope = scopes[0] if scopes else None
    venue = scope.venues[0] if scope and scope.venues else ""
    if scope and not venue and db is not None:
        last_venue = (
            db.query(Event.location)
            .filter(Event.league_id == scope.league.id, Event.location.isnot(None), Event.location != "")
            .order_by(Event.event_date.desc(), Event.id.desc()).limit(1).scalar()
        )
        venue = last_venue or (scope.league.pub.name if scope.league.pub else "")
    return {
        "league_id": scope.league.id if scope else None,
        "venue": venue,
        "name": translate("Quiz night", lang),
        "event_date": date.today().isoformat(),
        "quizmaster_name": " ".join(filter(None, [user.first_name, user.last_name])) or user.username,
    }


def _setup_pubs(db: Session, user: User) -> list:
    """Pubs whose setup wizard the user may open (#220); admins get every pub."""
    from ..pub_setup import setup_pubs

    return setup_pubs(db, user)


@router.get("/", response_class=HTMLResponse)
async def quizmaster_home(request: Request, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return login_redirect(request)
    scopes = quizmaster_scopes(db, user)
    events = []
    if scopes:
        events = (
            visible_events_query(db, user)
            .options(selectinload(Event.results).joinedload(EventResult.team), joinedload(Event.league))
            .order_by(Event.event_date.desc(), Event.id.desc()).limit(20).all()
        )
    cards = bound_cards(db, events)
    # One next step at a time: the newest unfinished draft the user may publish.
    next_draft = next((event for event in events if event.status == STATUS_DRAFT and not is_trial_night(event)
                       and can_edit_event(db, user, event)), None)
    setup_pubs = bool(user.is_admin) or bool(_setup_pubs(db, user))
    can_print = {event.id: can_print_winner_cards(db, user, event) for event in events}
    # #330: the start page leads with the next planned night the user may enter results for.
    from ..schedule import today_start, upcoming_nights
    planned = []
    for scope in scopes[:12]:
        if league_frozen(scope.league):
            continue
        planned += [night for night in upcoming_nights(db, scope.league.id, limit=3)
                    if can_enter_results(db, user, scope.league.id, night.location or "")]
    planned.sort(key=lambda night: (night.event_date, night.id))
    next_night = planned[0] if planned else None
    return templates.TemplateResponse(
        "quizmaster/index.html",
        {"request": request, "user": user, "scopes": scopes, "events": events,
         "next_night": next_night,
         "next_night_days": (next_night.event_date.date() - today_start().date()).days if next_night else None,
         "can_edit": {event.id: can_edit_event(db, user, event) for event in events},
         "can_export": {event.id: can_export_night(db, user, event) for event in events},
         "can_print_cards": can_print,
         "bound_cards": {event_id: event_cards for event_id, event_cards in cards.items() if can_print.get(event_id)},
         "prize_titles": PRIZE_TITLES,
         "card_warnings": card_warnings(db, events, cards),
         "card_reset": request.query_params.get("card_reset"),
         "csrf_token": csrf_token(request),
         "can_merge": {scope.league.id: can_merge_teams(db, user, scope.league.id) for scope in scopes},
         "can_certify": {scope.league.id: can_export_league(db, user, scope.league) for scope in scopes},
         "social_pubs": {scope.league.id: bool(scope.league.pub and can_post_for_pub(db, user, scope.league.pub))
                         for scope in scopes},
         "checkin_venues": {scope.league.id: (scope.venues or league_venues(db, scope.league.id))
                            for scope in scopes},
         "frozen_leagues": [scope.league for scope in scopes if league_frozen(scope.league)],
         "setup_pubs": setup_pubs,
         "next_draft": next_draft,
         "saved_event": next((event for event in events if str(event.id) == request.query_params.get("saved")), None),
         "saved": request.query_params.get("saved"),
         "saved_trial": request.query_params.get("trial") == "1"},
        status_code=200 if scopes or setup_pubs else 403,
    )


@router.get("/results/new", response_class=HTMLResponse)
async def new_results_form(request: Request, league_id: Optional[int] = None, venue: Optional[str] = None,
                           event_date: Optional[str] = None, quiz_set: Optional[str] = None,
                           db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return login_redirect(request)
    scopes = quizmaster_scopes(db, user)
    if not scopes:
        return RedirectResponse(url="/quizmaster/", status_code=303)
    values = _default_values(user, scopes, league_id, db, request_language(request))
    # Prefill from the season plan ("Enter results" on a planned night).
    venue = " ".join((venue or "").split())[:200]
    if venue and values["league_id"] and can_enter_results(db, user, values["league_id"], venue):
        values["venue"] = venue
    try:
        values["event_date"] = date.fromisoformat((event_date or "")[:10]).isoformat()
    except ValueError:
        pass
    values["quiz_set"] = clean_quiz_set(quiz_set) or ""
    return templates.TemplateResponse(
        "quizmaster/results_form.html", _form_context(request, db, user, scopes, values=values)
    )


async def _read_submission(request: Request, db: Session, event: Optional[Event] = None):
    form = await request.form()
    values = {
        "publish": form.get("action") != "draft",
        "confirm_new": form.get("confirm_new") == "1",
        "_csrf_ok": csrf_valid(request, form.get("csrf_token")),
        "league_id": None,
        "venue": " ".join((form.get("venue") or "").split()),
        "name": (form.get("name") or "").strip(),
        "event_date": (form.get("event_date") or "").strip(),
        "quizmaster_name": (form.get("quizmaster_name") or "").strip()[:100],
        "quiz_set": clean_quiz_set(form.get("quiz_set")) or "",
    }
    try:
        values["league_id"] = int(form.get("league_id") or 0) or None
    except ValueError:
        values["league_id"] = None
    league = event.league if event is not None else (db.get(League, values["league_id"]) if values["league_id"] else None)
    return values, parse_rows(form, event_rounds(event, league))


def _validate_header(db, user, values) -> List[str]:
    if not values.pop("_csrf_ok", False):
        return ["csrf"]
    errors = []
    if not values["venue"]:
        errors.append("missing_venue")
    if not values["name"]:
        errors.append("missing_name")
    try:
        values["_date"] = datetime.strptime(values["event_date"], "%Y-%m-%d")
    except ValueError:
        errors.append("invalid_date")
    if values["league_id"] is None or not can_enter_results(db, user, values["league_id"], values["venue"]):
        errors.append("not_allowed")
    return errors


def _save(db, user, event, values, rows):
    trial = is_trial_night(event)
    # A trial night (setup wizard) belongs to its pub: league and venue stay as created.
    league = db.get(League, event.league_id if trial else values["league_id"])
    is_new = event.id is None or not event.results
    was_status = None if is_new else event.status
    event.league_id = league.id
    event.name = values["name"][:100]
    if not trial:
        event.location = values["venue"][:200]
    # The form only has a day: a planned night (or webhook night) keeps its time.
    if event.event_date is None or event.event_date.date() != values["_date"].date():
        event.event_date = values["_date"]
        sync_card_expiry(db, event)
    event.quizmaster_name = values["quizmaster_name"] or user.username
    # A planned night keeps the set from the season plan unless the form names one.
    event.quiz_set = values.get("quiz_set") or (event.quiz_set if is_new else None)
    event.source = MANUAL_SOURCE
    event.status = STATUS_PUBLISHED if values.get("publish", True) else STATUS_DRAFT
    if is_trial_night(event):
        # A trial night (setup wizard) never counts: it stays a draft.
        event.status = STATUS_DRAFT
    if event.quizmaster_id is None:
        event.quizmaster_id = user.id
    refresh_night_key(db, event)
    db.flush()
    known_teams = ({team_id for (team_id,) in db.query(Team.id).filter(Team.league_id == league.id)}
                   if trial else set())
    booked = replace_results(db, event, league, rows_to_results(merge_sheet_rows(rows)), entered_by=user.id)
    if trial:
        # Remember the teams this trial created: deleting the trial removes exactly those.
        from ..pub_setup import record_trial_teams

        record_trial_teams(db, event, user, {result.team_id for result in booked} - known_teams)
    summary = f"{len(booked)} teams"
    if was_status is None:
        action = "created" if event.status == STATUS_PUBLISHED else "draft"
    elif was_status != event.status:
        action = "published" if event.status == STATUS_PUBLISHED else "unpublished"
    else:
        action = "updated"
    record_change(db, event, user, action, summary)
    from ..outbound_webhooks import notify_night_change

    notify_night_change(db, event, was_status)
    db.commit()


def _already_saved_night(db: Session, values: dict, rows: List[dict]) -> Optional[Event]:
    """The night a repeated submission of the new-results form already created.

    A double tap, a retry on slow pub Wi-Fi or "back and send again" posts the
    same form twice. Same league, venue, day and the same teams with the same
    points is that night again, not a second one; anything else (a second quiz
    on the same day) still becomes its own night.
    """
    try:
        typed = sorted((row.team_name.casefold(), row.points) for row in rows_to_results(rows))
    except ResultValidationError:
        return None
    if not typed:
        return None
    start = datetime.combine(values["_date"].date(), datetime.min.time())
    nights = (
        db.query(Event).options(selectinload(Event.results).joinedload(EventResult.team))
        .filter(Event.league_id == values["league_id"], Event.source == MANUAL_SOURCE,
                Event.event_date >= start, Event.event_date < start + timedelta(days=1))
        .filter(not_trial_night()).order_by(Event.id).all()
    )
    for night in nights:
        if normalize_venue(night.location) != normalize_venue(values["venue"]) or not night.results:
            continue
        if sorted((result.team.name.casefold(), result.points) for result in night.results) == typed:
            return night
    return None


@router.post("/results/new", response_class=HTMLResponse)
async def create_results(request: Request, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return login_redirect(request)
    scopes = quizmaster_scopes(db, user)
    values, rows = await _read_submission(request, db)
    errors = _validate_header(db, user, values)
    warnings = [] if errors or values["confirm_new"] else lookalike_warnings(db, values["league_id"], rows)
    if warnings:
        return templates.TemplateResponse(
            "quizmaster/results_form.html",
            _form_context(request, db, user, scopes, values=values, rows=rows, warnings=warnings),
        )
    if not errors:
        # One new night at a time per league: a second tap on "Publish" waits here
        # until the first one is saved and then finds its night below.
        db.query(League.id).filter(League.id == values["league_id"]).with_for_update().first()
        twin = _already_saved_night(db, values, rows)
        # "Save as draft", then "Publish" on the same form: publish that draft instead of
        # silently keeping it a draft (or starting a second night).
        publish_twin = (twin is not None and values["publish"] and twin.status == STATUS_DRAFT
                        and can_edit_event(db, user, twin))
        if twin is not None and not publish_twin:
            return RedirectResponse(url=f"/quizmaster/?saved={twin.id}", status_code=303)
        # Reuse the night that player check-ins already opened, if any.
        event = twin if publish_twin else find_quiz_night(db, values["league_id"], values["venue"],
                                                          values["_date"].date(), only_without_results=True)
        if league_frozen(db.get(League, values["league_id"])):
            errors.append("frozen")
            event = None
    if not errors:
        if event is None:
            event = Event()
            db.add(event)
        try:
            _save(db, user, event, values, rows)
            return RedirectResponse(url=f"/quizmaster/?saved={event.id}", status_code=303)
        except ResultValidationError as exc:
            db.rollback()
            errors.append(str(exc))
            event = None
    return templates.TemplateResponse(
        "quizmaster/results_form.html",
        _form_context(request, db, user, scopes, values=values, rows=rows,
                      errors=[error_message(code) for code in errors]),
        status_code=403 if errors in (["csrf"], ["not_allowed"], ["frozen"]) else 400,
    )


def _event_values(event: Event) -> dict:
    return {
        "league_id": event.league_id,
        "venue": event.location or "",
        "name": event.name,
        "event_date": event.event_date.date().isoformat() if event.event_date else "",
        "quizmaster_name": event.quizmaster_name or "",
        "quiz_set": event.quiz_set or "",
    }


def _event_rows(event: Event) -> List[dict]:
    def fmt(value):
        if value is None:
            return ""
        return str(int(value)) if float(value).is_integer() else str(value)

    players = event_team_players(event)
    return [
        {"team_name": result.team.name, "points": fmt(result.points),
         "players": ", ".join(players.get(result.team_id, [])),
         "tiebreak": fmt(result.tiebreak),
         "codes": result.sheet_codes or "",
         "rounds": [fmt(value) for value in (result.round_scores or [])]}
        for result in event.results
    ]


@router.get("/events/{event_id}/edit", response_class=HTMLResponse)
async def edit_results_form(request: Request, event_id: int, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return login_redirect(request)
    event = db.get(Event, event_id)
    if not event or not can_edit_event(db, user, event):
        return RedirectResponse(url="/quizmaster/", status_code=303)
    scopes = quizmaster_scopes(db, user)
    return templates.TemplateResponse(
        "quizmaster/results_form.html",
        _form_context(request, db, user, scopes, event=event,
                      values=_event_values(event), rows=_event_rows(event)),
    )


@router.post("/events/{event_id}/edit", response_class=HTMLResponse)
async def update_results(request: Request, event_id: int, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return login_redirect(request)
    event = db.get(Event, event_id)
    if not event or not can_edit_event(db, user, event):
        return RedirectResponse(url="/quizmaster/", status_code=303)
    scopes = quizmaster_scopes(db, user)
    values, rows = await _read_submission(request, db, event)
    errors = _validate_header(db, user, values)
    warnings = [] if errors or values["confirm_new"] else lookalike_warnings(db, values["league_id"], rows)
    if warnings:
        return templates.TemplateResponse(
            "quizmaster/results_form.html",
            _form_context(request, db, user, scopes, event=event, values=values, rows=rows, warnings=warnings),
        )
    if not errors:
        try:
            _save(db, user, event, values, rows)
            if is_trial_night(event):
                # "Publish" on a trial night: say clearly that it stayed a draft.
                return RedirectResponse(url=f"/quizmaster/?saved={event.id}&trial=1", status_code=303)
            return RedirectResponse(url=f"/quizmaster/?saved={event.id}", status_code=303)
        except ResultValidationError as exc:
            db.rollback()
            errors.append(str(exc))
    return templates.TemplateResponse(
        "quizmaster/results_form.html",
        _form_context(request, db, user, scopes, event=event, values=values, rows=rows,
                      errors=[error_message(code) for code in errors]),
        status_code=403 if errors in (["csrf"], ["not_allowed"]) else 400,
    )


# --------------------------------------------------------------------------- #
# Score sheet photo -> form rows (issue #223)                                  #
# --------------------------------------------------------------------------- #

SCAN_STATUS = {"no_photo": 400, "bad_type": 400, "unreadable": 400, "too_large": 413, "csrf": 403,
               "not_allowed": 403, "frozen": 403, "rate_limited": 429, "length_required": 411}
# Multipart overhead on top of the photo (boundaries, the header fields of the form).
SCAN_BODY_ALLOWANCE = 256 * 1024


async def _scan(request: Request, db: Session, event: Optional[Event] = None):
    """Read a photographed score sheet into the result form. Saves nothing:
    the quizmaster reviews the prefilled rows and saves or publishes as usual."""
    user = current_user(request, db)
    if not user:
        return login_redirect(request)
    if event is not None and not can_edit_event(db, user, event):
        return RedirectResponse(url="/quizmaster/", status_code=303)
    scopes = quizmaster_scopes(db, user)
    if not scopes and event is None:
        return RedirectResponse(url="/quizmaster/", status_code=303)

    def page(values, rows=None, *, scan=None, code=None, warnings=None):
        error = None
        if code:
            error = (score_sheet_scan.SCAN_ERRORS[code], {})
        values = {key: value for key, value in values.items() if not key.startswith("_")}
        return templates.TemplateResponse(
            "quizmaster/results_form.html",
            _form_context(request, db, user, scopes, event=event, values=values, rows=rows,
                          warnings=warnings, scan=scan, scan_error=error),
            status_code=SCAN_STATUS.get(code, 200),
        )

    fallback = (_event_values(event) if event is not None
                else _default_values(user, scopes, None, db, request_language(request)))
    if not score_sheet_scan.scan_enabled():
        return page(fallback, code="disabled")
    # Before the form is parsed: Starlette would spool a chunked upload of any size.
    problem = declared_body_size(request.headers, score_sheet_scan.MAX_UPLOAD_BYTES + SCAN_BODY_ALLOWANCE)
    if problem:
        return page(fallback, code=problem)

    values, _ = await _read_submission(request, db, event)
    form = await request.form()  # cached by Starlette
    if not values.pop("_csrf_ok", False):
        return page(fallback, code="csrf")
    league_id = event.league_id if event is not None else values["league_id"]
    if event is None:
        if league_id is None or not can_enter_results(db, user, league_id, values["venue"]):
            return page(fallback, code="not_allowed")
    league = event.league if event is not None else db.get(League, league_id)
    if league_frozen(league):
        return page(values, code="frozen")
    rounds = event_rounds(event, league)

    upload = form.get("sheet_photo")
    if upload is None or isinstance(upload, str) or not getattr(upload, "filename", None):
        return page(values, code="no_photo")
    limiter_key = f"user:{user.id}"
    # Memory/CPU cap, checked before the photo is decoded.
    if not score_sheet_scan.decode_limiter.allow(limiter_key):
        await upload.close()
        return page(values, code="rate_limited")
    data = await upload.read(score_sheet_scan.MAX_UPLOAD_BYTES + 1)
    content_type = getattr(upload, "content_type", "") or ""
    await upload.close()
    try:
        jpeg = await run_in_threadpool(score_sheet_scan.prepare_image, data, content_type)
        del data
        # Count only photos that really go to the API (cost cap per user).
        if not score_sheet_scan.scan_limiter.allow(limiter_key):
            raise score_sheet_scan.ScanError("rate_limited")
        # Give the DB connection back to the pool while waiting for the API (up to
        # a minute). Nothing was written; loaded objects are expired and reload
        # lazily on the next access, which checks out a fresh connection.
        db.rollback()
        answer = await run_in_threadpool(score_sheet_scan.read_sheet, jpeg, rounds)
        result = score_sheet_scan.build_rows(db, league_id, answer, rounds)
    except score_sheet_scan.ScanError as exc:
        return page(values, code=exc.code)
    # Look-alike check only for names that are not a known team yet.
    new_rows = [row for row in result.rows if "new" in row["flags"]]
    return page(values, result.rows, scan=result, warnings=lookalike_warnings(db, league_id, new_rows))


@router.post("/results/scan", response_class=HTMLResponse)
async def scan_new_results(request: Request, db: Session = Depends(get_db)):
    return await _scan(request, db)


@router.post("/events/{event_id}/scan", response_class=HTMLResponse)
async def scan_event_results(request: Request, event_id: int, db: Session = Depends(get_db)):
    event = db.get(Event, event_id)
    if event is None:
        return RedirectResponse(url="/quizmaster/", status_code=303)
    return await _scan(request, db, event)


# --------------------------------------------------------------------------- #
# Winner cards (#261)
# --------------------------------------------------------------------------- #

def _blocked(request: Request, user, kind: str, status_code: int):
    """A page with one message and a way back instead of a bare line of text.

    ``kind`` is ``forbidden``, ``expired`` (form token) or ``missing``.
    """
    return templates.TemplateResponse(
        "quizmaster/blocked.html", {"request": request, "user": user, "kind": kind}, status_code=status_code,
    )


@router.post("/events/{event_id}/winner-cards")
async def winner_cards_pdf(request: Request, event_id: int, db: Session = Depends(get_db)):
    """Create the night's four prize codes (once) and return them as printable business cards."""
    user = current_user(request, db)
    if not user:
        return login_redirect(request)
    event = db.get(Event, event_id)
    if event is None or not can_print_winner_cards(db, user, event):
        return _blocked(request, user, "forbidden", 403)
    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")):
        return _blocked(request, user, "expired", 403)
    cards = ensure_winner_cards(db, event)
    brand = Brand.from_venue(venue_brand(db, event.league_id, event.location))
    lang = request_language(request)
    pdf = await run_in_threadpool(render_cards_pdf, event, cards, public_base_url(request),
                                  lambda message: translate(message, lang), brand)
    filename = f"gewinnerkarten-{event.event_date.strftime('%Y-%m-%d')}-{event.id}.pdf"
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{filename}"', "Cache-Control": "no-store"})


@router.post("/events/{event_id}/winner-cards/{card_id}/reset")
async def winner_card_reset(request: Request, event_id: int, card_id: int, db: Session = Depends(get_db)):
    """Unbind a winner card that went to the wrong team; memberships made with it stay."""
    user = current_user(request, db)
    if not user:
        return login_redirect(request)
    event = db.get(Event, event_id)
    if event is None or not can_manage_winner_cards(db, user, event):
        return _blocked(request, user, "forbidden", 403)
    form = await request.form()
    if not csrf_valid(request, form.get("csrf_token")):
        return _blocked(request, user, "expired", 403)
    card = db.get(QRCode, card_id)
    if card is None or card.event_id != event.id or card.prize not in PRIZE_TITLES:
        return _blocked(request, user, "missing", 404)
    reset_card(db, card)
    db.commit()
    return RedirectResponse(url=f"/quizmaster/?card_reset={event.id}", status_code=303)


# --------------------------------------------------------------------------- #
# Certificates (Urkunden, #230)
# --------------------------------------------------------------------------- #

def _certificate_context(db: Session, league: League):
    from .leagues import league_brand

    brand_row = league_brand(db, league)
    venue = (brand_row.venue if brand_row is not None else None) or (league.pub.name if league.pub else None)
    return Brand.from_venue(brand_row), CertificateContext(league=league.name, season="", venue=venue)


@router.get("/certificates", response_class=HTMLResponse)
async def certificates_page(request: Request, league_id: Optional[int] = None, season: Optional[str] = None,
                            db: Session = Depends(get_db)):
    """Available certificates of a league's season, for quizmasters, publicans and admins."""
    user = current_user(request, db)
    if not user:
        return login_redirect(request)
    league = db.get(League, league_id) if league_id else None
    if league is None or not can_download_certificates(db, user, league):
        return _blocked(request, user, "forbidden", 403)
    seasons = league_seasons(db, league.id)
    selected = resolve_season(db, league.id, season) if seasons else None
    sets = certificate_sets(db, league, selected) if selected is not None else []
    return templates.TemplateResponse(
        "quizmaster/certificates.html",
        {"request": request, "user": user, "league": league, "seasons": seasons, "season": selected,
         "sets": sets, "place_titles": CERT_PLACE_TITLES,
         "fmt_points": lambda value: format_points(value, request_language(request))},
    )


@router.get("/certificates/{season_id}/{kind}.pdf")
async def certificates_pdf(request: Request, season_id: int, kind: str, team: Optional[int] = None,
                           db: Session = Depends(get_db)):
    """All certificates of one kind as one PDF, or one team's with ``?team=``."""
    user = current_user(request, db)
    season_row = db.get(Season, season_id)
    league = season_row.league if season_row is not None else None
    if not can_download_certificates(db, user, league):
        return _blocked(request, user, "forbidden", 403)
    if kind not in CERT_KINDS:
        return _blocked(request, user, "missing", 404)
    cert_set = certificate_set(db, league, season_row, kind)
    certificates = cert_set.certificates
    if team is not None:
        certificates = [cert for cert in certificates if cert.team_id == team]
    if not cert_set.available or not certificates:
        return _blocked(request, user, "missing", 404)
    brand, context = _certificate_context(db, league)
    context.season = season_row.name
    lang = request_language(request)
    pdf = await run_in_threadpool(render_certificates_pdf, certificates, context, brand, lang,
                                  lambda message: translate(message, lang), cert_set.provisional,
                                  cert_set.reference_date)
    filename = certificate_file_name(league, season_row, kind, certificates[0].team if team is not None else None)
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"',
                             "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


# --------------------------------------------------------------------------- #
# Teams: spot and merge duplicates
# --------------------------------------------------------------------------- #

MERGE_ERRORS = {
    "same_team": "Pick two different teams.",
    "different_league": "Only teams of the same league can be merged.",
    "same_night": "Both teams have a result on the same quiz night (%(team)s). Fix that night first.",
    "unknown_team": "Team not found.",
    "conflict": "The teams changed while merging. Please reload and try again.",
}


def duplicate_candidates(teams: List[Team]) -> List[tuple]:
    pairs = []
    for index, first in enumerate(teams):
        for second in teams[index + 1:]:
            score = similarity(first.name, second.name)
            if score >= SIMILARITY_THRESHOLD:
                pairs.append((score, first, second))
    pairs.sort(key=lambda pair: -pair[0])
    return [(first, second) for _, first, second in pairs[:20]]


def _teams_page(request, db, user, league, *, error=None, merged=None, status_code=200):
    teams = (
        db.query(Team).filter(Team.league_id == league.id).order_by(Team.name).all()
        if league else []
    )
    nights = {}
    if teams:
        from sqlalchemy import func as sa_func
        nights = dict(
            db.query(EventResult.team_id, sa_func.count(EventResult.id))
            .filter(EventResult.team_id.in_([team.id for team in teams]))
            .group_by(EventResult.team_id)
            .all()
        )
    leagues = db.query(League).filter(League.is_active == True, League.pub_group_id.is_(None)).order_by(League.name).all()  # noqa: E712
    # Only the leagues this person may tidy up: a publican does not need the
    # names of other pubs' leagues in the picker.
    leagues = [item for item in leagues if can_merge_teams(db, user, item.id)]
    return templates.TemplateResponse(
        "quizmaster/teams.html",
        {"request": request, "user": user, "league": league, "leagues": leagues, "teams": teams,
         "nights": nights, "candidates": duplicate_candidates(teams), "error": error, "merged": merged,
         "csrf_token": csrf_token(request)},
        status_code=status_code,
    )


def _pick_league(db: Session, league_id: Optional[int]) -> Optional[League]:
    if league_id:
        return db.get(League, league_id)
    return db.query(League).filter(League.is_active == True, League.pub_group_id.is_(None)).order_by(League.name).first()  # noqa: E712


@router.get("/teams", response_class=HTMLResponse)
async def teams_page(request: Request, league_id: Optional[int] = None, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return login_redirect(request)
    league = _pick_league(db, league_id)
    if league is None or not can_merge_teams(db, user, league.id):
        return RedirectResponse(url="/quizmaster/", status_code=303)
    return _teams_page(request, db, user, league, merged=request.query_params.get("merged"))


@router.post("/teams/merge", response_class=HTMLResponse)
async def merge_teams_view(request: Request, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return login_redirect(request)
    form = await request.form()
    try:
        source = db.get(Team, int(form.get("source_id") or 0))
        target = db.get(Team, int(form.get("target_id") or 0))
    except ValueError:
        source = target = None
    league = db.get(League, (target or source).league_id) if (target or source) else None
    if league is None or not can_merge_teams(db, user, league.id):
        return RedirectResponse(url="/quizmaster/", status_code=303)
    if not csrf_valid(request, form.get("csrf_token")):
        return _teams_page(request, db, user, league, error=("Your form expired. Please try again.", {}),
                           status_code=403)
    if source is None or target is None:
        return _teams_page(request, db, user, league, error=(MERGE_ERRORS["unknown_team"], {}), status_code=400)
    try:
        source_id, source_name = source.id, source.name
        merge_teams(db, source, target)
        admin_audit.audit(db, user, admin_audit.MERGE, target,
                          {"merged_team_id": source_id, "merged_team_name": source_name, "into_team_id": target.id,
                           "league_id": league.id})
        db.commit()
    except IntegrityError:
        # Someone booked a result for one of the teams at the same moment.
        db.rollback()
        return _teams_page(request, db, user, league, error=(MERGE_ERRORS["conflict"], {}), status_code=409)
    except TeamMergeError as exc:
        db.rollback()
        key, _, detail = str(exc).partition(":")
        return _teams_page(request, db, user, league, error=(MERGE_ERRORS.get(key, MERGE_ERRORS["unknown_team"]),
                                                             {"team": detail}), status_code=400)
    return RedirectResponse(url=f"/quizmaster/teams?league_id={league.id}&merged={target.id}", status_code=303)


# --------------------------------------------------------------------------- #
# Venue: publicans manage their quizmasters
# --------------------------------------------------------------------------- #

VENUE_MESSAGES = {
    "added": "Quizmaster added.",
    "updated": "Rights saved.",
    "removed": "Quizmaster removed.",
    "unknown_user": "No account with this username or email. Ask the person to register first, then add them.",
    "already": "This person is already a quizmaster here.",
    "ambiguous_user": "This username and this email belong to different accounts. Please enter the email address of the person you mean.",
    "csrf": "Your form expired. Please try again.",
    "brand_saved": "Share image look saved.",
    "logo_invalid": "The logo could not be read. Please upload a PNG, JPEG or WebP image up to 5 MB.",
    "color_invalid": "Please pick colours as #rrggbb.",
}


def _venue_from(params) -> tuple:
    try:
        league_id = int(params.get("league_id") or 0)
    except ValueError:
        league_id = 0
    return league_id, " ".join((params.get("venue") or "").split())


def can_manage_venue(db: Session, user: Optional[User], league_id: int, venue: str) -> bool:
    return bool(user and venue and (user.is_admin or is_publican(db, user, league_id, venue)))


def _venue_page(request, db, user, league, venue, *, message=None, error=None, status_code=200):
    venue_key = normalize_venue(venue)
    grants = [
        grant for grant in db.query(LeagueQuizmaster).filter(LeagueQuizmaster.league_id == league.id).all()
        if not (grant.venue or "").strip() or normalize_venue(grant.venue) == venue_key
    ]
    grants.sort(key=lambda grant: (grant.user.username or "").casefold() if grant.user else "")
    publicans = [
        grant for grant in db.query(VenuePublican).filter(VenuePublican.league_id == league.id).all()
        if normalize_venue(grant.venue) == venue_key
    ]
    # Publicans of the pub that runs this league (multi-pub)
    if league.pub is not None and normalize_venue(league.pub.name) == venue_key:
        listed = {grant.user_id for grant in publicans}
        publicans += [link for link in league.pub.publicans if link.user_id not in listed]
    brand = venue_brand(db, league.id, venue)
    from urllib.parse import urlencode

    from .invitations import invitation_panel

    # E-mail invitations for people without an account yet (#214)
    invite_panel = invitation_panel(
        request, db, user, league=league, venue=venue,
        return_to="/quizmaster/venue?" + urlencode({"league_id": league.id, "venue": venue}) + "#invitations")
    return templates.TemplateResponse(
        "quizmaster/venue.html",
        {"request": request, "user": user, "league": league, "venue": venue, "grants": grants,
         "publicans": publicans, "message": message, "error": error, "csrf_token": csrf_token(request),
         "brand": brand, "brand_background": (brand and valid_color(brand.background_color)) or DEFAULT_BACKGROUND,
         "brand_accent": (brand and valid_color(brand.accent_color)) or DEFAULT_ACCENT,
         "brand_version": int(brand.updated_at.timestamp()) if brand and brand.updated_at else 0,
         "invite_panel": invite_panel},
        status_code=status_code,
    )


def _venue_redirect(league_id: int, venue: str, message: str) -> RedirectResponse:
    from urllib.parse import urlencode
    query = urlencode({"league_id": league_id, "venue": venue, "msg": message})
    return RedirectResponse(url=f"/quizmaster/venue?{query}", status_code=303)


@router.get("/venue", response_class=HTMLResponse)
async def venue_page(request: Request, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return login_redirect(request)
    league_id, venue = _venue_from(request.query_params)
    league = db.get(League, league_id) if league_id else None
    if league is None or not can_manage_venue(db, user, league.id, venue):
        return RedirectResponse(url="/quizmaster/", status_code=303)
    message = VENUE_MESSAGES.get(request.query_params.get("msg") or "")
    return _venue_page(request, db, user, league, venue, message=message)


@router.post("/venue/quizmasters", response_class=HTMLResponse)
async def add_venue_quizmaster(request: Request, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return login_redirect(request)
    form = await request.form()
    league_id, venue = _venue_from(form)
    league = db.get(League, league_id) if league_id else None
    if league is None or not can_manage_venue(db, user, league.id, venue):
        return RedirectResponse(url="/quizmaster/", status_code=303)
    if not csrf_valid(request, form.get("csrf_token")):
        return _venue_page(request, db, user, league, venue, error=VENUE_MESSAGES["csrf"], status_code=403)
    login = (form.get("account") or "").strip()
    target = None
    if login:
        matches = (
            db.query(User)
            .filter((func.lower(User.username) == login.lower()) | (func.lower(User.email) == login.lower()))
            .filter(User.is_active != False)  # noqa: E712
            .limit(2)
            .all()
        )
        if len(matches) > 1:
            # Someone's username is another person's email: never guess.
            return _venue_page(request, db, user, league, venue, error=VENUE_MESSAGES["ambiguous_user"],
                               status_code=400)
        target = matches[0] if matches else None
    if target is None:
        return _venue_page(request, db, user, league, venue, error=VENUE_MESSAGES["unknown_user"], status_code=400)
    existing = db.query(LeagueQuizmaster).filter(
        LeagueQuizmaster.league_id == league.id, LeagueQuizmaster.user_id == target.id).all()
    if any(not (g.venue or "").strip() or normalize_venue(g.venue) == normalize_venue(venue) for g in existing):
        return _venue_page(request, db, user, league, venue, error=VENUE_MESSAGES["already"], status_code=400)
    grant = LeagueQuizmaster(
        league_id=league.id, user_id=target.id, venue=venue, created_by=user.id,
        can_edit_all_nights=form.get("can_edit_all_nights") == "1",
        can_merge_teams=form.get("can_merge_teams") == "1",
    )
    db.add(grant)
    admin_audit.audit(db, user, admin_audit.ROLE_GRANT, grant,
                      {"role": "quizmaster", "league_id": league.id, "venue": venue, "user_id": target.id,
                       "can_edit_all_nights": grant.can_edit_all_nights, "can_merge_teams": grant.can_merge_teams},
                      label=f"{target.username} @ {league.name} / {venue}")
    db.commit()
    return _venue_redirect(league.id, venue, "added")


@router.post("/venue/quizmasters/{grant_id}", response_class=HTMLResponse)
async def update_venue_quizmaster(request: Request, grant_id: int, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return login_redirect(request)
    form = await request.form()
    grant = db.get(LeagueQuizmaster, grant_id)
    league_id, venue = _venue_from(form)
    # Publicans manage the grants of their own venue only; league-wide grants
    # (no venue) belong to the admins.
    if (grant is None or grant.league_id != league_id or not (grant.venue or "").strip()
            or normalize_venue(grant.venue) != normalize_venue(venue)
            or not can_manage_venue(db, user, league_id, venue)):
        return RedirectResponse(url="/quizmaster/", status_code=303)
    if not csrf_valid(request, form.get("csrf_token")):
        return _venue_page(request, db, user, grant.league, venue, error=VENUE_MESSAGES["csrf"], status_code=403)
    grant_label = f"{grant.user.username if grant.user else grant.user_id} @ {grant.league.name} / {grant.venue}"
    if form.get("action") == "remove":
        admin_audit.audit(db, user, admin_audit.ROLE_REVOKE, grant,
                          {"role": "quizmaster", "league_id": grant.league_id, "venue": grant.venue,
                           "user_id": grant.user_id}, label=grant_label)
        db.delete(grant)
        db.commit()
        return _venue_redirect(league_id, venue, "removed")
    before = admin_audit.values(grant)
    grant.can_edit_all_nights = form.get("can_edit_all_nights") == "1"
    grant.can_merge_teams = form.get("can_merge_teams") == "1"
    changes = admin_audit.diff(before, admin_audit.values(grant))
    if changes:
        admin_audit.audit(db, user, admin_audit.UPDATE, grant, changes, label=grant_label)
    db.commit()
    return _venue_redirect(league_id, venue, "updated")


# --------------------------------------------------------------------------- #
# Venue: look of the share images (colours + logo)
# --------------------------------------------------------------------------- #

def _latest_night(db: Session, league_id: int, venue: str) -> Optional[Event]:
    """Newest published night with results at this venue (venue matched like the rights)."""
    key = normalize_venue(venue)
    candidates = (
        db.query(Event.id, Event.location)
        .filter(Event.league_id == league_id, Event.status == STATUS_PUBLISHED,
                Event.results.any())
        .order_by(Event.event_date.desc(), Event.id.desc())
    )
    for event_id, location in candidates:
        if normalize_venue(location) == key:
            return db.get(Event, event_id)
    return None


@router.post("/venue/brand", response_class=HTMLResponse)
async def save_venue_brand(request: Request, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return login_redirect(request)
    form = await request.form()
    league_id, venue = _venue_from(form)
    league = db.get(League, league_id) if league_id else None
    if league is None or not can_manage_venue(db, user, league.id, venue):
        return RedirectResponse(url="/quizmaster/", status_code=303)
    back = str(form.get("next") or "")
    wizard = re.fullmatch(r"/quizmaster/setup/(\d+)(#[a-z]+)?", back)

    def failed(key: str, status_code: int):
        if wizard:
            # Sent from the setup wizard (#220): show the error there, at the colours step.
            request.session["pub_setup_flash"] = {"message": VENUE_MESSAGES[key], "kind": "error", "params": {}}
            return RedirectResponse(url=f"/quizmaster/setup/{wizard.group(1)}#brand", status_code=303)
        return _venue_page(request, db, user, league, venue, error=VENUE_MESSAGES[key], status_code=status_code)

    if not csrf_valid(request, form.get("csrf_token")):
        return failed("csrf", 403)
    background = valid_color(form.get("background_color"))
    accent = valid_color(form.get("accent_color"))
    if not background or not accent:
        return failed("color_invalid", 400)
    logo_png = None
    upload = form.get("logo")
    if upload is not None and getattr(upload, "filename", ""):
        data = await upload.read(5 * 1024 * 1024 + 1)
        try:
            logo_png = normalize_logo(data)
        except ValueError:
            return failed("logo_invalid", 400)
    brand = venue_brand(db, league.id, venue)
    if brand is None:
        brand = VenueBrand(league_id=league.id, venue=venue[:200])
        db.add(brand)
    brand.background_color = background
    brand.accent_color = accent
    if logo_png is not None:
        brand.logo_png = logo_png
    elif form.get("remove_logo") == "1":
        brand.logo_png = None
    brand.updated_at = datetime.utcnow()
    db.commit()
    if wizard:
        # Saved from the setup wizard (#220): continue there.
        request.session["pub_setup_flash"] = {"message": "Share image look saved.", "kind": "success", "params": {}}
        return RedirectResponse(url=back, status_code=303)
    return _venue_redirect(league.id, venue, "brand_saved")


@router.get("/venue/brand-preview.png")
async def venue_brand_preview(request: Request, db: Session = Depends(get_db)):
    """The share image of the venue's latest night (or sample teams) in the saved look."""
    user = current_user(request, db)
    league_id, venue = _venue_from(request.query_params)
    league = db.get(League, league_id) if league_id else None
    if league is None or not can_manage_venue(db, user, league.id, venue):
        return Response(status_code=404)
    event = _latest_night(db, league.id, venue)
    if event is not None:
        card = night_card(event, night_rows(event), host=request.url.hostname)
    else:
        card = NightCard(venue=venue, date_label=date.today().strftime("%d.%m.%Y"), quizmaster=user.username,
                         league=league.name, footer_url=request.url.hostname,
                         winners=[{"placement": 1, "team": "Quizzly Bears", "quiz_points": 48},
                                  {"placement": 2, "team": "Pub Fiction", "quiz_points": 45},
                                  {"placement": 3, "team": "Brainiacs", "quiz_points": 41}])
    fmt = "story" if request.query_params.get("format") == "story" else "square"
    png = await run_in_threadpool(render_night, card, Brand.from_venue(venue_brand(db, league.id, venue)), fmt)
    return Response(content=png, media_type="image/png", headers={"Cache-Control": "private, no-store"})
