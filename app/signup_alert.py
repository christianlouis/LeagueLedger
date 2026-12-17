"""Hourly mail to the operator when people sign up.

Run by a Kubernetes CronJob shortly after every full hour: ``python -m app.signup_alert``.
It looks at the previous full hour (UTC, ``[hour - 1h, hour)``) and mails a short
German list to ``SIGNUP_ALERT_TO`` (default ``ADMIN_EMAIL``) with

* invitations that were redeemed (who, as what, where),
* new accounts,
* new teams (leagues of demo pubs are left out).

Nothing new, no mail. Stateless: the window follows the clock, so a run that is
late within its hour still covers the same hour; a run that is skipped entirely
loses that hour (it is a heads-up, not an audit log). Only display names and
usernames go into the mail, no e-mail addresses.
"""
from __future__ import annotations

import argparse
import html
import logging
import os
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import List, Optional, Tuple

from sqlalchemy.orm import Session

from .models import Invitation, League, Pub, Team, User

logger = logging.getLogger(__name__)

ROLE_DE = {"quizmaster": "Quizmaster", "venue_publican": "Wirt", "pub_publican": "Wirt"}


@dataclass
class Digest:
    start: datetime
    end: datetime
    invitations: List[str] = field(default_factory=list)
    users: List[str] = field(default_factory=list)
    teams: List[str] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not (self.invitations or self.users or self.teams)


def window(now: Optional[datetime] = None) -> Tuple[datetime, datetime]:
    """The previous full hour in naive UTC, as stored in the database."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is not None:
        now = now.astimezone(timezone.utc).replace(tzinfo=None)
    end = now.replace(minute=0, second=0, microsecond=0)
    return end - timedelta(hours=1), end


def _user_label(user: Optional[User]) -> str:
    if user is None:
        return "(gelöschtes Konto)"
    name = user.display_name
    return name if name == user.username else f"{name} ({user.username})"


def _place(invitation: Invitation) -> str:
    if invitation.pub is not None:
        return invitation.pub.name
    if (invitation.venue or "").strip():
        return invitation.venue
    return invitation.league.name if invitation.league else ""


def collect(db: Session, start: datetime, end: datetime) -> Digest:
    digest = Digest(start, end)
    redeemed = (db.query(Invitation)
                .filter(Invitation.accepted_at >= start, Invitation.accepted_at < end)
                .order_by(Invitation.accepted_at).all())
    for invitation in redeemed:
        who = _user_label(db.get(User, invitation.accepted_by) if invitation.accepted_by else None)
        meant_for = invitation.label or "Mail-Einladung"
        role = ROLE_DE.get(invitation.role, invitation.role)
        digest.invitations.append(f"{meant_for}: angenommen von {who} als {role}, {_place(invitation)}")
    for user in (db.query(User).filter(User.created_at >= start, User.created_at < end)
                 .order_by(User.id).all()):
        how = f"über {user.oauth_provider.capitalize()}" if user.oauth_provider else "mit Passwort"
        verified = "" if user.is_verified else ", Mail noch nicht bestätigt"
        digest.users.append(f"{_user_label(user)}, {how}{verified}")
    teams = (db.query(Team).outerjoin(League, Team.league_id == League.id)
             .outerjoin(Pub, League.pub_id == Pub.id)
             .filter(Team.created_at >= start, Team.created_at < end)
             .filter((Pub.id.is_(None)) | (Pub.is_demo.isnot(True)))
             .order_by(Team.id).all())
    for team in teams:
        league = team.league.name if team.league else "ohne Liga"
        owner = f", angelegt von {_user_label(team.owner)}" if team.owner else ""
        digest.teams.append(f"{team.name} ({league}){owner}")
    return digest


def _berlin(dt: datetime) -> str:
    from zoneinfo import ZoneInfo
    return dt.replace(tzinfo=timezone.utc).astimezone(ZoneInfo("Europe/Berlin")).strftime("%H:%M")


def render(digest: Digest) -> Tuple[str, str, str]:
    """(subject, plain text, html)."""
    counts = []
    if digest.invitations:
        counts.append(f"{len(digest.invitations)} Einladung(en) angenommen")
    if digest.users:
        counts.append(f"{len(digest.users)} neue(s) Konto/Konten")
    if digest.teams:
        counts.append(f"{len(digest.teams)} neue(s) Team(s)")
    subject = "LeagueLedger: " + ", ".join(counts)
    span = f"{digest.start:%d.%m.%Y}, {_berlin(digest.start)} bis {_berlin(digest.end)} Uhr"
    sections = [("Eingelöste Einladungen", digest.invitations), ("Neue Konten", digest.users),
                ("Neue Teams", digest.teams)]
    base = os.getenv("LEAGUELEDGER_BASE_URL", "https://app.leagueledger.net").rstrip("/")
    plain = [f"Neu in LeagueLedger ({span}):", ""]
    parts = [f"<p>Neu in LeagueLedger ({html.escape(span)}):</p>"]
    for title, rows in sections:
        if not rows:
            continue
        plain.append(title + ":")
        plain.extend(f"- {row}" for row in rows)
        plain.append("")
        parts.append(f"<h3>{html.escape(title)}</h3><ul>"
                     + "".join(f"<li>{html.escape(row)}</li>" for row in rows) + "</ul>")
    plain.append(f"Admin: {base}/admin/")
    parts.append(f'<p><a href="{html.escape(base)}/admin/">LeagueLedger Admin</a></p>')
    return subject, "\n".join(plain), "".join(parts)


def recipient() -> str:
    return (os.getenv("SIGNUP_ALERT_TO") or os.getenv("ADMIN_EMAIL") or "").strip()


def run(db: Session, now: Optional[datetime] = None, dry_run: bool = False, send=None) -> Digest:
    start, end = window(now)
    digest = collect(db, start, end)
    if digest.empty:
        logger.info("Signup alert %s-%s: nothing new", start, end)
        return digest
    to = recipient()
    subject, plain, body = render(digest)
    logger.info("Signup alert %s-%s: %d invitations, %d users, %d teams", start, end,
                len(digest.invitations), len(digest.users), len(digest.teams))
    if dry_run or not to:
        if not to:
            logger.warning("Signup alert: no SIGNUP_ALERT_TO/ADMIN_EMAIL, not sending")
        return digest
    if send is None:
        from .utils.mail import send_email_now as send
    if not send(to, subject, body, plain):
        logger.error("Signup alert: sending failed")
    return digest


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Mail the operator about new sign-ups of the last hour.")
    parser.add_argument("--dry-run", action="store_true", help="only log what would be sent")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    from .db import SessionLocal

    db = SessionLocal()
    try:
        run(db, dry_run=args.dry_run)
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
