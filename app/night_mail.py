"""Mail after the quiz night (#229).

The morning after a published quiz night (09:00 Europe/Berlin, or right away
when the night is published later than that) every player who opted in gets
one mail: the team's place and quiz points, league points, the season table
(top 5 and the own team), the next planned night and links to the night and
league pages.

Recipients: **attendance**, not membership. Only users on the night's player
list (``EventPlayer.user_id``, from check-in, QR scan or the quizmaster's
list) whose team has a result that night. Team members who stayed at home get
nothing. Plus: the user ticked "Mail nach jedem Quizabend" (default off),
the account is active and the address verified.

Idempotent: a ``NightMailDelivery`` row per (user, night) is claimed (unique)
*before* the mail goes out. A job that dies mid-send leaves the row on
"sending" and that mail is not repeated (at most once). Failed SMTP sends are
retried by later runs, up to ``MAX_ATTEMPTS``.

Run by a Kubernetes CronJob: ``python -m app.night_mail`` (see
docs/deployment/night-mail.md). Nights older than ``NIGHT_MAIL_MAX_AGE_DAYS``
(default 7) are never mailed, so switching the job on does not mail history.
"""
from __future__ import annotations

import argparse
import hmac
import logging
import os
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Callable, List, Optional

from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .i18n import DEFAULT_LANGUAGE, translate, user_language
from .league_tables import all_time_record, guest_list_on, split_guests
from .models import Event, EventPlayer, League, NightMailDelivery, User
from .night_report import night_rows
from .quiz_results import league_standings, published_only
from .schedule import has_time, today_start, upcoming_nights
from .seasons import current_season

logger = logging.getLogger(__name__)

TOP = 5
MAX_ATTEMPTS = 3
STATUS_SENDING = "sending"
STATUS_SENT = "sent"
STATUS_FAILED = "failed"
TOKEN_PURPOSE = "night-mail-unsubscribe:v1"
UNSUBSCRIBE_PATH = "/mail/unsubscribe"
# Version of the opt-in wording the user agreed to (consent record, GDPR Art. 7).
# Bump it when the text of the opt-in box changes.
CONSENT_VERSION = "2026-12-11"
CONSENT_SOURCES = ("profile", "offer")
# Delivery rows only exist to keep the job idempotent; nothing older is needed.
RETENTION_DAYS = 90


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "") or default)
    except ValueError:
        return default


def send_hour() -> int:
    return min(max(_int_env("NIGHT_MAIL_SEND_HOUR", 9), 0), 23)


def max_age_days() -> int:
    return max(_int_env("NIGHT_MAIL_MAX_AGE_DAYS", 7), 1)


def localnow() -> datetime:
    """Quiz nights are stored as naive local time (Europe/Berlin)."""
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo(os.getenv("TZ_LOCAL", "Europe/Berlin"))).replace(tzinfo=None)
    except Exception:  # pragma: no cover - zoneinfo data missing
        return datetime.now()


def base_url() -> str:
    from .utils import mail
    return (mail.APP_BASE_URL or "").rstrip("/")


# --------------------------------------------------------------------------- #
# Opt-in and the unsubscribe token
# --------------------------------------------------------------------------- #

def set_opt_in(user: User, enabled: bool, now: Optional[datetime] = None,
               source: Optional[str] = None) -> None:
    """Switch the night mail on or off. Opting in records when, where and which wording."""
    if enabled and not user.night_mail_opt_in:
        user.night_mail_opt_in_at = now or datetime.now(timezone.utc).replace(tzinfo=None)
        user.night_mail_opt_in_source = source if source in CONSENT_SOURCES else "profile"
        user.night_mail_opt_in_version = CONSENT_VERSION
    elif not enabled:
        user.night_mail_opt_in_at = None
        user.night_mail_opt_in_source = None
        user.night_mail_opt_in_version = None
    user.night_mail_opt_in = bool(enabled)


def delete_user_deliveries(db: Session, user_id: int) -> None:
    """Remove a user's delivery log (account deletion)."""
    db.query(NightMailDelivery).filter(NightMailDelivery.user_id == user_id).delete(synchronize_session=False)


def prune_deliveries(db: Session, now: Optional[datetime] = None, days: int = RETENTION_DAYS) -> int:
    """Delete delivery rows older than ``days`` (storage limitation). Returns how many."""
    cutoff = (now or _utcnow()) - timedelta(days=days)
    removed = (db.query(NightMailDelivery).filter(NightMailDelivery.created_at < cutoff)
               .delete(synchronize_session=False))
    db.commit()
    return removed


def _signature(user_id: int) -> str:
    from .security_config import get_secret_key, sign_value

    # Bound to its own purpose string: the token cannot be replayed as a
    # check-in or any other signature, and only switches off the night mail.
    return sign_value(get_secret_key(), TOKEN_PURPOSE, str(int(user_id)))


def unsubscribe_token(user_id: int) -> str:
    """``<user id>.<signature>``: only good for switching off this user's night mail."""
    return f"{int(user_id)}.{_signature(int(user_id))}"


def user_id_from_token(token: Optional[str]) -> Optional[int]:
    if not token or not isinstance(token, str) or len(token) > 200:
        return None
    raw_id, _, signature = token.partition(".")
    if not raw_id.isdigit() or not signature:
        return None
    user_id = int(raw_id)
    if not hmac.compare_digest(_signature(user_id), signature):
        return None
    return user_id


def unsubscribe_url(user_id: int) -> str:
    return f"{base_url()}{UNSUBSCRIBE_PATH}?token={unsubscribe_token(user_id)}"


# --------------------------------------------------------------------------- #
# Which nights, which people
# --------------------------------------------------------------------------- #

def send_after(event: Event) -> datetime:
    """09:00 on the day after the night (local time)."""
    return datetime.combine(event.event_date.date() + timedelta(days=1), time(send_hour()))


def due_events(db: Session, now: Optional[datetime] = None) -> List[Event]:
    """Published nights with results whose mail time has come, not older than the age limit."""
    now = now or localnow()
    last_day = now.date() - timedelta(days=1 if now.time() >= time(send_hour()) else 2)
    first_day = now.date() - timedelta(days=max_age_days())
    return (
        db.query(Event)
        .join(League, League.id == Event.league_id)
        .filter(published_only(), Event.results.any(), League.is_active.isnot(False))
        .filter(Event.event_date >= datetime.combine(first_day, time.min),
                Event.event_date < datetime.combine(last_day + timedelta(days=1), time.min))
        .order_by(Event.event_date, Event.id)
        .all()
    )


def recipients(db: Session, event: Event) -> List[tuple]:
    """``(user, team_id)`` of opted-in, active, verified players of ``event`` not mailed yet."""
    team_ids = {result.team_id for result in event.results}
    handled = {
        row.user_id for row in db.query(NightMailDelivery).filter(NightMailDelivery.event_id == event.id)
        if row.status != STATUS_FAILED or row.attempts >= MAX_ATTEMPTS
    }
    rows = (
        db.query(EventPlayer, User)
        .join(User, User.id == EventPlayer.user_id)
        .filter(EventPlayer.event_id == event.id, EventPlayer.user_id.isnot(None))
        .filter(User.night_mail_opt_in.is_(True), User.is_active.is_(True), User.is_verified.is_(True))
        .order_by(EventPlayer.id)
        .all()
    )
    found, seen = [], set()
    for player, user in rows:
        if user.id in seen or user.id in handled or player.team_id not in team_ids or not user.email:
            continue
        seen.add(user.id)
        found.append((user, player.team_id))
    return found


# --------------------------------------------------------------------------- #
# Content
# --------------------------------------------------------------------------- #

@dataclass
class NightSummary:
    event: Event
    league: League
    rows: List[dict]
    table: List[dict]
    guests: List[dict]
    season_name: Optional[str]
    next_night: Optional[Event]
    night_url: str
    league_url: str
    team_rows: dict = field(default_factory=dict)


def summarize(db: Session, event: Event, now: Optional[datetime] = None) -> NightSummary:
    """Everything the mails of one night share (computed once per night)."""
    now = now or localnow()
    league = event.league
    rows = night_rows(event)
    night_date = event.event_date.date()
    season = current_season(db, event.league_id, today=night_date)
    if season is not None and not (season.start_date <= night_date <= season.end_date):
        season = None
    cutoff = datetime.combine(season.start_date, time.min) if season else None
    table = league_standings(db, event.league_id, cutoff=cutoff, around_event=event, include_event=True)
    record = all_time_record(db, league) if guest_list_on(league) else None
    table, guests = split_guests(league, table, record)
    venue_next = upcoming_nights(db, event.league_id, venue=event.location, limit=1, since=today_start(now))
    next_night = venue_next[0] if venue_next else None
    if next_night is None:
        league_next = upcoming_nights(db, event.league_id, limit=1, since=today_start(now))
        next_night = league_next[0] if league_next else None
    base = base_url()
    league_url = (f"{base}/leagues/{league.slug}" if league.slug and league.is_active
                  else f"{base}/leaderboard/?league_id={league.id}")
    return NightSummary(
        event=event, league=league, rows=rows, table=table, guests=guests,
        season_name=season.name if season else None, next_night=next_night,
        night_url=f"{base}/leaderboard/nights/{event.id}", league_url=league_url,
        team_rows={row["team_id"]: row for row in rows},
    )


def _long_date(day: date, lang: str) -> str:
    try:
        from babel.dates import format_date
        return format_date(day, format="full", locale="de_DE" if lang == "de" else "en_GB")
    except Exception:  # pragma: no cover - babel data missing
        return day.strftime("%d.%m.%Y")


def compose(summary: NightSummary, user: User, team_id: int) -> dict:
    """Subject, HTML, plain text and headers of one night mail, in the user's language."""
    from .utils import mail

    lang = user_language(user) or DEFAULT_LANGUAGE
    event = summary.event
    team_row = summary.team_rows.get(team_id)
    in_table = [dict(entry, own=entry["id"] == team_id) for entry in summary.table[:TOP]]
    own_entry = next((entry for entry in summary.table if entry["id"] == team_id), None)
    own_below = dict(own_entry, own=True) if own_entry and own_entry["rank"] and own_entry not in summary.table[:TOP] else None
    own_guest = next((entry for entry in summary.guests if entry["id"] == team_id), None)
    next_night = summary.next_night
    context = {
        "username": user.display_name,
        "team_name": team_row["team"] if team_row else "",
        "placement": team_row["placement"] if team_row else None,
        "teams_count": len(summary.rows),
        "quiz_points": team_row["quiz_points"] if team_row else None,
        "league_points": team_row["league_points"] if team_row else None,
        "night_title": event.name,
        "venue": event.location or "",
        "night_date": _long_date(event.event_date.date(), lang),
        "league_name": summary.league.name,
        "season_name": summary.season_name,
        "table": in_table,
        "own_below": own_below,
        "own_guest": own_guest is not None,
        "next_night": None if next_night is None else {
            "date": _long_date(next_night.event_date.date(), lang),
            "time": next_night.event_date.strftime("%H:%M") if has_time(next_night) else None,
            "venue": next_night.location or "",
            "name": next_night.name,
        },
        "night_url": summary.night_url,
        "league_url": summary.league_url,
        "unsubscribe_url": unsubscribe_url(user.id),
        "profile_url": f"{base_url()}/auth/profile#night-mail",
    }
    html = mail.render_mail("email/night_mail.html", lang, **context)
    text = mail.render_mail("email/night_mail.txt", lang, **context)
    if team_row:
        subject = translate("%(team)s: place %(place)s – %(night)s", lang) % {
            "team": team_row["team"], "place": team_row["placement"], "night": event.location or event.name}
    else:
        subject = translate("Your quiz night at %(night)s", lang) % {"night": event.location or event.name}
    headers = {
        "List-Unsubscribe": f"<{context['unsubscribe_url']}>",
        "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
        "Auto-Submitted": "auto-generated",
    }
    return {"subject": subject, "html": html, "text": text, "headers": headers, "lang": lang}


# --------------------------------------------------------------------------- #
# Sending
# --------------------------------------------------------------------------- #

def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def claim(db: Session, user_id: int, event_id: int) -> bool:
    """Reserve the (user, night) mail. False when another run already has it."""
    row = (db.query(NightMailDelivery)
           .filter(NightMailDelivery.user_id == user_id, NightMailDelivery.event_id == event_id).first())
    if row is None:
        try:
            db.add(NightMailDelivery(user_id=user_id, event_id=event_id, status=STATUS_SENDING, attempts=1))
            db.commit()
            return True
        except IntegrityError:
            db.rollback()
            return False
    if row.status != STATUS_FAILED or row.attempts >= MAX_ATTEMPTS:
        return False
    # Conditional update: of two parallel runs only one turns "failed" into "sending".
    taken = db.execute(
        update(NightMailDelivery)
        .where(NightMailDelivery.id == row.id, NightMailDelivery.status == STATUS_FAILED)
        .values(status=STATUS_SENDING, attempts=NightMailDelivery.attempts + 1)
    ).rowcount
    db.commit()
    return bool(taken)


def _finish(db: Session, user_id: int, event_id: int, ok: bool) -> None:
    db.execute(
        update(NightMailDelivery)
        .where(NightMailDelivery.user_id == user_id, NightMailDelivery.event_id == event_id)
        .values(status=STATUS_SENT if ok else STATUS_FAILED, sent_at=_utcnow() if ok else None)
    )
    db.commit()


@dataclass
class RunStats:
    nights: int = 0
    sent: int = 0
    failed: int = 0
    skipped: int = 0
    pruned: int = 0
    planned: List[tuple] = field(default_factory=list)


def run(db: Session, now: Optional[datetime] = None, send: Optional[Callable[..., bool]] = None,
        dry_run: bool = False) -> RunStats:
    """Send every due night mail once. ``send(email_to, subject, html, text, headers) -> bool``."""
    if send is None:
        from .utils import mail
        send = mail.send_email_now
    now = now or localnow()
    stats = RunStats()
    for event in due_events(db, now):
        people = recipients(db, event)
        if not people:
            continue
        stats.nights += 1
        summary = summarize(db, event, now)
        # Plain values: a rollback in claim() would expire the ORM objects.
        jobs = [(user.id, user.email, team_id) for user, team_id in people]
        for user_id, email, team_id in jobs:
            if dry_run:
                stats.planned.append((user_id, event.id))
                continue
            user = db.get(User, user_id)
            if user is not None:
                # Reload: the user may have unsubscribed since the recipients were read.
                db.refresh(user)
            if user is None or not user.night_mail_opt_in or not claim(db, user_id, event.id):
                stats.skipped += 1
                continue
            try:
                message = compose(summary, db.get(User, user_id), team_id)
                ok = bool(send(email, message["subject"], message["html"], message["text"], message["headers"]))
            except Exception:  # one broken mail must not stop the others
                logger.exception("Night mail for event %s failed", event.id)
                ok = False
            _finish(db, user_id, event.id, ok)
            if ok:
                stats.sent += 1
            else:
                stats.failed += 1
    if not dry_run:
        stats.pruned = prune_deliveries(db)
    return stats


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Send the mails after the quiz night (#229).")
    parser.add_argument("--dry-run", action="store_true", help="only count what would be sent")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    from .db import SessionLocal

    db = SessionLocal()
    try:
        stats = run(db, dry_run=args.dry_run)
        if not args.dry_run:
            # Same job, own opt-in: "results are out" push per device (#279).
            from .push import run_night_push
            try:
                pushed = run_night_push(db)
                if pushed:
                    logger.info("Night push: %d devices notified", pushed)
            except Exception:  # push trouble must not fail the mail job
                logger.exception("Night push failed")
    finally:
        db.close()
    if args.dry_run:
        logger.info("Night mail dry run: %d mails due", len(stats.planned))
    else:
        logger.info("Night mail: %d nights, %d sent, %d failed, %d skipped, %d old deliveries pruned",
                    stats.nights, stats.sent, stats.failed, stats.skipped, stats.pruned)
    return 1 if stats.failed and not stats.sent else 0


if __name__ == "__main__":
    sys.exit(main())
