"""Team sign-ups for quiz nights and short news on the wallet passes.

Sign-up: a team member says "we will probably come" to a planned night. It
is not a reservation (the table booking is separate): the pub and the
quizmaster see who is likely to come, and the team gets reminders.

News: one short line on the team's wallet passes, announced with a lock-screen
notification (Apple: a back field with ``changeMessage``; Google: a pass
message). :func:`current_news` picks the newest line that applies to a team:

* ``team``: a captain's message to the team (at most ``TEAM_NEWS_PER_DAY`` a day),
* ``night``: a quizmaster's or pub's message to the teams of one night
  (signed-up teams only, or every team of the league),
* ``cancelled``: written when a night that teams signed up for is cancelled,
* reminders, computed: the evening before a night the team signed up for,
  and on the quiz day for every team of the league.

News shows for ``NEWS_HOURS``; reminders end a few hours after the start.
Manual news also goes out as Web Push to members who turned it on.
"""
from __future__ import annotations

import logging
from datetime import datetime, time, timedelta
from typing import Dict, List, Optional

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import localtime
from .i18n import translate
from .models import Event, Team, TeamMembership, TeamNightSignup, User, WalletNews

logger = logging.getLogger(__name__)

NEWS_MAX = 140
NEWS_HOURS = 24
TEAM_NEWS_PER_DAY = 3
NIGHT_NEWS_PER_DAY = 3
SIGNUP_NIGHTS = 4  # upcoming nights offered on the team page
DAY_REMINDER_AT = time(10, 0)  # quiz day, every team of the league
EVE_REMINDER_AT = time(18, 0)  # evening before, signed-up teams
REMINDER_HOURS_AFTER_START = 3

KIND_TEAM = "team"
KIND_NIGHT = "night"
KIND_CANCELLED = "cancelled"


def utcnow() -> datetime:
    from .wallet import utcnow as _utcnow

    return _utcnow()


def clean_text(value: Optional[str]) -> str:
    return " ".join((value or "").split())[:NEWS_MAX]


# --- sign-ups ----------------------------------------------------------------------------


def is_member(db: Session, user: Optional[User], team: Optional[Team]) -> bool:
    if not user or not team:
        return False
    return db.query(TeamMembership.id).filter_by(user_id=user.id, team_id=team.id).first() is not None


def can_lead_team(db: Session, user: Optional[User], team: Optional[Team]) -> bool:
    """Captains, team admins, the owner and site admins may write to the team's passes."""
    if not user or not team:
        return False
    if getattr(user, "is_admin", False) or getattr(team, "owner_id", None) == user.id:
        return True
    membership = db.query(TeamMembership).filter_by(user_id=user.id, team_id=team.id).first()
    return bool(membership and (membership.is_captain or membership.is_admin))


def open_nights(db: Session, team: Team, limit: int = SIGNUP_NIGHTS) -> List[Event]:
    """Planned nights of the team's league a team can sign up for (soonest first)."""
    if not team or not team.league_id:
        return []
    from .schedule import upcoming_nights

    return upcoming_nights(db, team.league_id, limit=limit)


def signed_event_ids(db: Session, team_id: int, event_ids: Optional[List[int]] = None) -> set:
    query = db.query(TeamNightSignup.event_id).filter(TeamNightSignup.team_id == team_id)
    if event_ids is not None:
        if not event_ids:
            return set()
        query = query.filter(TeamNightSignup.event_id.in_(event_ids))
    return {row.event_id for row in query.all()}


def can_sign_up(event: Optional[Event], team: Optional[Team]) -> bool:
    from .quiz_results import STATUS_PLANNED

    return bool(event and team and team.league_id and event.league_id == team.league_id
                and event.status == STATUS_PLANNED
                and event.event_date >= datetime.combine(localtime.local_today(), time.min))


def sign_up(db: Session, team: Team, event: Event, user: Optional[User]) -> bool:
    """Sign the team up (idempotent). True when a new sign-up was written."""
    if db.query(TeamNightSignup.id).filter_by(team_id=team.id, event_id=event.id).first():
        return False
    try:
        with db.begin_nested():
            db.add(TeamNightSignup(team_id=team.id, event_id=event.id, user_id=user.id if user else None))
            db.flush()
    except IntegrityError:  # double click / second replica
        return False
    return True


def withdraw(db: Session, team: Team, event: Event) -> bool:
    return db.query(TeamNightSignup).filter_by(team_id=team.id, event_id=event.id).delete(
        synchronize_session=False) > 0


def signups_by_event(db: Session, event_ids: List[int]) -> Dict[int, List[str]]:
    """Team names signed up per night, sorted by name (for the quizmaster and the pub)."""
    if not event_ids:
        return {}
    rows = (db.query(TeamNightSignup.event_id, Team.name)
            .join(Team, Team.id == TeamNightSignup.team_id)
            .filter(TeamNightSignup.event_id.in_(event_ids)).all())
    result: Dict[int, List[str]] = {}
    for event_id, name in rows:
        result.setdefault(event_id, []).append(name)
    return {key: sorted(names, key=str.casefold) for key, names in result.items()}


def signed_team_ids(db: Session, event_id: int) -> List[int]:
    return [row.team_id for row in db.query(TeamNightSignup.team_id).filter_by(event_id=event_id).all()]


# --- writing news ------------------------------------------------------------------------


def _recent(db: Session, **filters) -> int:
    since = utcnow() - timedelta(hours=24)
    return db.query(WalletNews.id).filter_by(**filters).filter(WalletNews.created_at >= since).count()


def team_news_left(db: Session, team: Team) -> int:
    return max(0, TEAM_NEWS_PER_DAY - _recent(db, kind=KIND_TEAM, team_id=team.id))


def night_news_left(db: Session, event: Event) -> int:
    return max(0, NIGHT_NEWS_PER_DAY - _recent(db, kind=KIND_NIGHT, event_id=event.id))


def post_team_news(db: Session, team: Team, user: User, text: str) -> Optional[WalletNews]:
    text = clean_text(text)
    if not text or team_news_left(db, team) <= 0:
        return None
    news = WalletNews(kind=KIND_TEAM, team_id=team.id, league_id=team.league_id, text=text, user_id=user.id)
    db.add(news)
    return news


def post_night_news(db: Session, event: Event, user: User, text: str, signed_only: bool = True) -> Optional[WalletNews]:
    text = clean_text(text)
    if not text or night_news_left(db, event) <= 0:
        return None
    news = WalletNews(kind=KIND_NIGHT, event_id=event.id, league_id=event.league_id, text=text,
                      signed_only=signed_only, user_id=user.id)
    db.add(news)
    return news


def note_cancellation(db: Session, event: Event, user: Optional[User]) -> Optional[WalletNews]:
    """A night was cancelled: tell the teams that signed up (nothing when none did)."""
    if not signed_team_ids(db, event.id):
        return None
    news = WalletNews(kind=KIND_CANCELLED, event_id=event.id, league_id=event.league_id,
                      signed_only=True, user_id=user.id if user else None)
    db.add(news)
    return news


def news_team_ids(db: Session, news: WalletNews) -> List[int]:
    """Teams whose passes show this news."""
    if news.kind == KIND_TEAM:
        return [news.team_id] if news.team_id else []
    if news.signed_only or news.kind == KIND_CANCELLED:
        return signed_team_ids(db, news.event_id)
    return [row.id for row in db.query(Team.id).filter(Team.league_id == news.league_id).all()]


# --- reading news (one line per pass) ----------------------------------------------------


def _night_label(event: Event, lang: str) -> str:
    from .schedule import has_time

    day = event.event_date.strftime("%d.%m.")
    if has_time(event):
        return translate("%(day)s at %(time)s", lang) % {"day": day, "time": event.event_date.strftime("%H:%M")}
    return day


def _render(news: WalletNews, event: Optional[Event], lang: str) -> str:
    if news.kind == KIND_CANCELLED and event is not None:
        return translate("Cancelled: the quiz night on %(night)s does not take place.", lang) % {
            "night": _night_label(event, lang)}
    return news.text or ""


def current_news(db: Session, team: Team, lang: str, now_local: Optional[datetime] = None,
                 now_utc: Optional[datetime] = None) -> Optional[dict]:
    """The newest line for the team's passes: ``{"key", "text"}`` or None.

    ``key`` changes whenever the line is a new piece of news (the Google
    message id, and the reason for a notification on the phone).
    """
    if not team or not team.league_id:
        return None
    now_local = now_local or localtime.local_now()
    now_utc = now_utc or utcnow()
    since = now_utc - timedelta(hours=NEWS_HOURS)
    candidates = []  # (moment in UTC, key, text)

    signed = signed_event_ids(db, team.id)
    rows = (db.query(WalletNews)
            .filter(WalletNews.created_at >= since, WalletNews.league_id == team.league_id)
            .order_by(WalletNews.created_at.desc(), WalletNews.id.desc())
            .limit(50).all())
    for news in rows:
        if news.kind == KIND_TEAM and news.team_id != team.id:
            continue
        if news.kind in (KIND_NIGHT, KIND_CANCELLED):
            if (news.signed_only or news.kind == KIND_CANCELLED) and news.event_id not in signed:
                continue
        event = db.get(Event, news.event_id) if news.event_id else None
        text = _render(news, event, lang)
        if text:
            candidates.append((news.created_at, f"n{news.id}", text))

    from .quiz_results import STATUS_PLANNED
    from .schedule import has_time, upcoming_nights

    for event in upcoming_nights(db, team.league_id, limit=2, since=now_local - timedelta(hours=REMINDER_HOURS_AFTER_START)):
        if event.status != STATUS_PLANNED:
            continue
        day = event.event_date.date()
        start = event.event_date if has_time(event) else datetime.combine(day, time(23, 59))
        if now_local > start + timedelta(hours=REMINDER_HOURS_AFTER_START):
            continue
        venue = event.location or ""
        is_signed = event.id in signed
        if day == now_local.date() and now_local.time() >= DAY_REMINDER_AT:
            if is_signed:
                text = translate("Today %(when)s: quiz night at %(venue)s. Your team plans to come, see you there!", lang)
            else:
                text = translate("Today %(when)s: quiz night at %(venue)s. Coming? Let the pub know on your team page.", lang)
            when = translate("at %(time)s", lang) % {"time": event.event_date.strftime("%H:%M")} if has_time(event) else ""
            moment = localtime.to_utc(datetime.combine(day, DAY_REMINDER_AT))
            candidates.append((moment, f"d{event.id}{'s' if is_signed else ''}",
                               " ".join((text % {"when": when, "venue": venue}).split()).replace(" :", ":")))
        elif is_signed and day == now_local.date() + timedelta(days=1) and now_local.time() >= EVE_REMINDER_AT:
            text = translate("Tomorrow: quiz night at %(venue)s (%(night)s). Your team plans to come.", lang)
            moment = localtime.to_utc(datetime.combine(now_local.date(), EVE_REMINDER_AT))
            candidates.append((moment, f"e{event.id}", text % {"venue": venue, "night": _night_label(event, lang)}))
    if not candidates:
        return None
    moment, key, text = max(candidates, key=lambda item: item[0])
    league = getattr(team, "league", None)
    return {"key": key, "text": text[:NEWS_MAX + 60], "title": league.name if league else ""}


# --- Web Push for manual news ------------------------------------------------------------


def push_news_later(news_id: int) -> None:
    """BackgroundTasks entry: Web Push the news to members of the teams it is for.

    Then refresh the wallet passes of those teams right away instead of
    waiting for the next round of the 10-minute loop.
    """
    from .db import SessionLocal

    db = SessionLocal()
    try:
        news = db.get(WalletNews, news_id)
        if news is None:
            return
        team_ids = news_team_ids(db, news)
        try:
            _web_push(db, news, team_ids)
        except Exception:  # pragma: no cover - push must never break the request
            logger.exception("Web Push for wallet news %s failed", news_id)
        try:
            from .wallet import apple_enabled, google_enabled, refresh_passes

            if team_ids and (apple_enabled() or google_enabled()):
                refresh_passes(db, team_ids=team_ids)
        except Exception:  # pragma: no cover
            logger.exception("Wallet refresh after news %s failed", news_id)
    finally:
        db.close()


def _web_push(db: Session, news: WalletNews, team_ids: List[int]) -> int:
    from . import push
    from .i18n import user_language

    if not push.any_enabled() or not team_ids:
        return 0
    event = db.get(Event, news.event_id) if news.event_id else None
    sent = 0
    seen = set()
    members = (db.query(TeamMembership.user_id, TeamMembership.team_id, Team.name)
               .join(Team, Team.id == TeamMembership.team_id)
               .filter(TeamMembership.team_id.in_(team_ids)).all())
    for user_id, team_id, team_name in members:
        if user_id in seen or (news.user_id is not None and user_id == news.user_id):
            continue
        seen.add(user_id)
        user = db.get(User, user_id)
        if user is None or not getattr(user, "is_active", True):
            continue
        lang = user_language(user) or "de"
        sent += push.send_to_user(db, user_id, team_name, _render(news, event, lang),
                                  f"/teams/{team_id}", f"news-{news.id}")
    return sent
