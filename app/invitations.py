"""Invitations to the quizmaster and publican roles (#214).

Two kinds: by e-mail (the link goes to one address) and as a shareable link
without an address (``email`` NULL, ``label`` = who it is meant for), which
the inviter sends themselves, e.g. via WhatsApp. A link invitation proves no
address, so it never verifies or takes over an existing account.

Who may invite whom:

* admins: every role (league quizmaster, venue publican, pub publican);
* publicans: quizmasters for their own venue only.

The invitation link carries ``secrets.token_urlsafe(32)``; the database keeps
only its SHA-256 hash. A link is valid for ``INVITE_TTL``, once, and only while
the person who sent it is still allowed to invite to that role. Resending
replaces the token (the old link stops working) and restarts the 14 days.
"""
from __future__ import annotations

import hashlib
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import List, Optional, Tuple

from sqlalchemy import func
from sqlalchemy.orm import Session

from . import admin_audit
from .models import Invitation, InvitationSend, League, LeagueQuizmaster, Pub, PubPublican, User, VenuePublican
from .quiz_results import is_publican, normalize_venue

ROLE_QUIZMASTER = "quizmaster"
ROLE_VENUE_PUBLICAN = "venue_publican"
ROLE_PUB_PUBLICAN = "pub_publican"
ROLES = (ROLE_QUIZMASTER, ROLE_VENUE_PUBLICAN, ROLE_PUB_PUBLICAN)

INVITE_TTL = timedelta(days=14)
# The same address cannot be mailed again (new invitation or resend) within this window ...
RESEND_COOLDOWN = timedelta(minutes=10)
# ... and nobody sends more than this many invitation mails per day.
MAX_SENDS_PER_DAY = 50

EMAIL_MAX_LENGTH = 100  # users.email is VARCHAR(100)
VENUE_MAX_LENGTH = 200
LABEL_MAX_LENGTH = 100
TOKEN_MAX_LENGTH = 128
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class InvitationError(Exception):
    """Invitation refused; ``message`` is an English msgid for the flash."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def now() -> datetime:
    """Naive UTC, like the other timestamps in the database."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_token() -> str:
    return secrets.token_urlsafe(32)


def normalize_email(value: Optional[str]) -> str:
    return (value or "").strip().lower()


def clean_label(value: Optional[str]) -> str:
    return " ".join(str(value or "").split())[:LABEL_MAX_LENGTH]


def is_link(invitation: Invitation) -> bool:
    """A shareable link invitation (no e-mail address)."""
    return not invitation.email


def recipient(invitation: Invitation) -> str:
    """Who the invitation is for, for lists and messages: the address or the link's label."""
    return invitation.email or invitation.label or ""


def clean_venue(value: Optional[str]) -> str:
    return " ".join((value or "").split())[:VENUE_MAX_LENGTH]


def role_label(role: str) -> str:
    """English msgid for the role (translate before showing it)."""
    return "Quizmaster" if role == ROLE_QUIZMASTER else "Publican"


def place_name(invitation: Invitation) -> str:
    if invitation.role == ROLE_PUB_PUBLICAN:
        return invitation.pub.name if invitation.pub else ""
    if (invitation.venue or "").strip():
        return invitation.venue
    return invitation.league.name if invitation.league else ""


def is_league_wide(invitation: Invitation) -> bool:
    return invitation.role == ROLE_QUIZMASTER and not (invitation.venue or "").strip()


# --------------------------------------------------------------------------- #
# Permissions
# --------------------------------------------------------------------------- #

def _scope_valid(db: Session, role: str, league_id: Optional[int], venue: str, pub_id: Optional[int]) -> bool:
    if role == ROLE_PUB_PUBLICAN:
        pub = db.get(Pub, pub_id) if pub_id else None
        return pub is not None and bool(pub.is_active) and league_id is None
    if role not in (ROLE_QUIZMASTER, ROLE_VENUE_PUBLICAN) or pub_id is not None:
        return False
    league = db.get(League, league_id) if league_id else None
    # Group leagues carry the group table only; nobody enters results there.
    if league is None or not league.is_active or league.pub_group_id is not None:
        return False
    return role == ROLE_QUIZMASTER or bool(venue)


def can_invite(db: Session, user: Optional[User], role: str, league_id: Optional[int] = None,
               venue: Optional[str] = None, pub_id: Optional[int] = None) -> bool:
    """Admins invite to every role; publicans invite quizmasters for their own venue."""
    if user is None or user.is_active is False:
        return False
    venue = clean_venue(venue)
    if not _scope_valid(db, role, league_id, venue, pub_id):
        return False
    if user.is_admin:
        return True
    return role == ROLE_QUIZMASTER and bool(venue) and is_publican(db, user, league_id, venue)


def can_manage(db: Session, user: Optional[User], invitation: Invitation) -> bool:
    """Revoke / resend: whoever may send this invitation today."""
    return can_invite(db, user, invitation.role, invitation.league_id, invitation.venue, invitation.pub_id)


# --------------------------------------------------------------------------- #
# Lookup
# --------------------------------------------------------------------------- #

def is_pending(invitation: Invitation, at: Optional[datetime] = None) -> bool:
    at = at or now()
    return invitation.accepted_at is None and invitation.revoked_at is None and invitation.expires_at > at


def find_by_token(db: Session, token: Optional[str]) -> Optional[Invitation]:
    if not token or len(token) > TOKEN_MAX_LENGTH:
        return None
    digest = hash_token(token)
    invitation = db.query(Invitation).filter(Invitation.token_hash == digest).first()
    if invitation is None or not secrets.compare_digest(invitation.token_hash, digest):
        return None
    return invitation


def usable_invitation(db: Session, token: Optional[str]) -> Optional[Invitation]:
    """The invitation behind ``token`` if it can still be accepted, else None.

    Callers show one generic message for every ``None`` (unknown, expired,
    revoked, used, inviter lost the right), so the page reveals nothing.
    """
    invitation = find_by_token(db, token)
    if invitation is None or not is_pending(invitation):
        return None
    inviter = db.get(User, invitation.invited_by) if invitation.invited_by else None
    if not can_manage(db, inviter, invitation):
        return None
    return invitation


def _same_scope(query, role: str, league_id: Optional[int], pub_id: Optional[int]):
    query = query.filter(Invitation.role == role)
    query = query.filter(Invitation.league_id == league_id) if league_id else query.filter(Invitation.league_id.is_(None))
    return query.filter(Invitation.pub_id == pub_id) if pub_id else query.filter(Invitation.pub_id.is_(None))


def open_invitations(db: Session, *, league_id: Optional[int] = None, pub_id: Optional[int] = None,
                     venue: Optional[str] = None, roles: Tuple[str, ...] = ROLES) -> List[Invitation]:
    """Not yet accepted or revoked invitations of a league (optionally one venue) or a pub, newest first."""
    query = db.query(Invitation).filter(Invitation.accepted_at.is_(None), Invitation.revoked_at.is_(None),
                                        Invitation.role.in_(roles))
    if pub_id is not None:
        query = query.filter(Invitation.pub_id == pub_id)
    if league_id is not None:
        query = query.filter(Invitation.league_id == league_id)
    rows = query.order_by(Invitation.last_sent_at.desc()).limit(200).all()
    if venue is not None:
        key = normalize_venue(venue)
        rows = [row for row in rows if normalize_venue(row.venue) == key]
    return rows


# --------------------------------------------------------------------------- #
# Create / resend / revoke
# --------------------------------------------------------------------------- #

def sends_today(db: Session, inviter: User, at: datetime) -> int:
    """Invitation mails ``inviter`` sent in the last 24 hours, resends included."""
    return (
        db.query(func.count(InvitationSend.id))
        .filter(InvitationSend.inviter_id == inviter.id, InvitationSend.sent_at > at - timedelta(days=1))
        .scalar()
    ) or 0


def _check_daily_limit(db: Session, inviter: User, at: datetime) -> None:
    if sends_today(db, inviter, at) >= MAX_SENDS_PER_DAY:
        raise InvitationError("You have sent a lot of invitations today. Please try again tomorrow.")


def _log_send(db: Session, invitation: Invitation, inviter: User, at: datetime) -> None:
    db.add(InvitationSend(invitation=invitation, inviter_id=inviter.id, sent_at=at))


def _check_cooldown(invitation: Invitation, at: datetime) -> None:
    if invitation.last_sent_at and invitation.last_sent_at > at - RESEND_COOLDOWN:
        raise InvitationError("This address just got an invitation. Please wait a few minutes before sending it again.")


@dataclass
class SentInvitation:
    invitation: Invitation
    token: str
    resent: bool


def invite(db: Session, inviter: User, email: str, role: str, *, league_id: Optional[int] = None,
           venue: Optional[str] = None, pub_id: Optional[int] = None, can_edit_all_nights: bool = False,
           can_merge_teams: bool = False, language: Optional[str] = None) -> SentInvitation:
    """Create an invitation, or renew the open one for the same address and role.

    Does not commit; the caller commits and then sends the mail with the
    returned plain token (which is never stored).
    """
    email = normalize_email(email)
    venue = clean_venue(venue)
    if len(email) > EMAIL_MAX_LENGTH or not EMAIL_PATTERN.match(email):
        raise InvitationError("Please enter a valid e-mail address.")
    if role not in ROLES or not can_invite(db, inviter, role, league_id, venue, pub_id):
        raise InvitationError("You may not send this invitation.")
    if role == ROLE_PUB_PUBLICAN:
        venue = ""
    can_edit_all_nights = bool(can_edit_all_nights) and role == ROLE_QUIZMASTER
    can_merge_teams = bool(can_merge_teams) and role == ROLE_QUIZMASTER
    at = now()
    existing = [
        row for row in _same_scope(db.query(Invitation), role, league_id, pub_id)
        .filter(func.lower(Invitation.email) == email, Invitation.accepted_at.is_(None), Invitation.revoked_at.is_(None))
        .all()
        if normalize_venue(row.venue) == normalize_venue(venue)
    ]
    if existing:
        invitation = existing[0]
        _check_cooldown(invitation, at)
        _check_daily_limit(db, inviter, at)
        invitation.can_edit_all_nights = can_edit_all_nights
        invitation.can_merge_teams = can_merge_teams
        invitation.invited_by = inviter.id
        token = _renew(invitation, at, language)
        _log_send(db, invitation, inviter, at)
        admin_audit.audit(db, inviter, admin_audit.INVITE, invitation, {**_audit_scope(invitation), "resent": True})
        return SentInvitation(invitation, token, resent=True)
    _check_daily_limit(db, inviter, at)
    token = new_token()
    invitation = Invitation(
        email=email, role=role, league_id=league_id if role != ROLE_PUB_PUBLICAN else None,
        venue=venue or None, pub_id=pub_id if role == ROLE_PUB_PUBLICAN else None,
        can_edit_all_nights=can_edit_all_nights, can_merge_teams=can_merge_teams,
        token_hash=hash_token(token), language=language, invited_by=inviter.id,
        created_at=at, last_sent_at=at, send_count=1, expires_at=at + INVITE_TTL,
    )
    db.add(invitation)
    _log_send(db, invitation, inviter, at)
    admin_audit.audit(db, inviter, admin_audit.INVITE, invitation, _audit_scope(invitation))
    return SentInvitation(invitation, token, resent=False)


def create_link(db: Session, inviter: User, label: str, role: str, *, league_id: Optional[int] = None,
                venue: Optional[str] = None, pub_id: Optional[int] = None, can_edit_all_nights: bool = False,
                can_merge_teams: bool = False, language: Optional[str] = None) -> SentInvitation:
    """Create a link invitation (no address) that the inviter shares themselves.

    Same scope, rights, single use and 14 days as an e-mail invitation; counts
    towards the daily cap. Does not commit; the plain token is returned once.
    """
    label = clean_label(label)
    venue = clean_venue(venue)
    if not label:
        raise InvitationError("Please enter who the link is for.")
    if role not in ROLES or not can_invite(db, inviter, role, league_id, venue, pub_id):
        raise InvitationError("You may not send this invitation.")
    if role == ROLE_PUB_PUBLICAN:
        venue = ""
    at = now()
    _check_daily_limit(db, inviter, at)
    token = new_token()
    invitation = Invitation(
        email=None, label=label, role=role, league_id=league_id if role != ROLE_PUB_PUBLICAN else None,
        venue=venue or None, pub_id=pub_id if role == ROLE_PUB_PUBLICAN else None,
        can_edit_all_nights=bool(can_edit_all_nights) and role == ROLE_QUIZMASTER,
        can_merge_teams=bool(can_merge_teams) and role == ROLE_QUIZMASTER,
        token_hash=hash_token(token), language=language, invited_by=inviter.id,
        created_at=at, last_sent_at=at, send_count=1, expires_at=at + INVITE_TTL,
    )
    db.add(invitation)
    _log_send(db, invitation, inviter, at)
    admin_audit.audit(db, inviter, admin_audit.INVITE, invitation, {**_audit_scope(invitation), "link": True})
    return SentInvitation(invitation, token, resent=False)


def _audit_scope(invitation: Invitation) -> dict:
    """What an invitation grants, for the admin audit log (never its token)."""
    return {"role": invitation.role, "league_id": invitation.league_id, "venue": invitation.venue,
            "pub_id": invitation.pub_id, "can_edit_all_nights": bool(invitation.can_edit_all_nights),
            "can_merge_teams": bool(invitation.can_merge_teams)}


def _renew(invitation: Invitation, at: datetime, language: Optional[str]) -> str:
    token = new_token()
    invitation.token_hash = hash_token(token)
    invitation.last_sent_at = at
    invitation.expires_at = at + INVITE_TTL
    invitation.send_count = (invitation.send_count or 0) + 1
    if language:
        invitation.language = language
    return token


def resend(db: Session, user: User, invitation: Invitation) -> str:
    """New link for an open (possibly expired) invitation; the old link stops working.

    The caller mails it (e-mail invitation) or shows it to share (link invitation)."""
    if invitation.accepted_at is not None or invitation.revoked_at is not None:
        raise InvitationError("This invitation was already accepted or revoked.")
    if not can_manage(db, user, invitation):
        raise InvitationError("You may not send this invitation.")
    at = now()
    if not is_link(invitation):  # a new link mails nobody, so no cooldown
        _check_cooldown(invitation, at)
    _check_daily_limit(db, user, at)
    token = _renew(invitation, at, None)
    _log_send(db, invitation, user, at)
    admin_audit.audit(db, user, admin_audit.INVITE, invitation, {**_audit_scope(invitation), "resent": True})
    return token


def revoke(db: Session, user: User, invitation: Invitation) -> None:
    if not can_manage(db, user, invitation):
        raise InvitationError("You may not send this invitation.")
    if invitation.accepted_at is None and invitation.revoked_at is None:
        invitation.revoked_at = now()
        invitation.revoked_by = user.id
        admin_audit.audit(db, user, admin_audit.INVITE_REVOKE, invitation, _audit_scope(invitation))


# --------------------------------------------------------------------------- #
# Accept
# --------------------------------------------------------------------------- #

def grant_role(db: Session, invitation: Invitation, user: User) -> bool:
    """Give ``user`` the invited role; False if they already had it."""
    grant = _new_grant(db, invitation, user)
    if grant is None:
        return False
    db.add(grant)
    admin_audit.audit(db, user, admin_audit.ROLE_GRANT, grant,
                      {**_audit_scope(invitation), "user_id": user.id, "invitation_id": invitation.id,
                       "invited_by": invitation.invited_by},
                      label=f"{user.username} @ {place_name(invitation)}")
    return True


def _new_grant(db: Session, invitation: Invitation, user: User):
    """The role row ``invitation`` gives ``user``, or None if they already have it."""
    if invitation.role == ROLE_PUB_PUBLICAN:
        if db.query(PubPublican.id).filter_by(pub_id=invitation.pub_id, user_id=user.id).first():
            return None
        return PubPublican(pub_id=invitation.pub_id, user_id=user.id, created_by=invitation.invited_by)
    venue_key = normalize_venue(invitation.venue)
    if invitation.role == ROLE_VENUE_PUBLICAN:
        rows = db.query(VenuePublican).filter_by(league_id=invitation.league_id, user_id=user.id).all()
        if any(normalize_venue(row.venue) == venue_key for row in rows):
            return None
        return VenuePublican(league_id=invitation.league_id, user_id=user.id, venue=invitation.venue)
    rows = db.query(LeagueQuizmaster).filter_by(league_id=invitation.league_id, user_id=user.id).all()
    # A league-wide grant covers every venue; a venue grant does not cover the league.
    if any(not (row.venue or "").strip() or (venue_key and normalize_venue(row.venue) == venue_key) for row in rows):
        return None
    return LeagueQuizmaster(
        league_id=invitation.league_id, user_id=user.id, venue=invitation.venue or None,
        can_edit_all_nights=bool(invitation.can_edit_all_nights), can_merge_teams=bool(invitation.can_merge_teams),
        created_by=invitation.invited_by,
    )


def redeem(db: Session, invitation: Invitation, user: User) -> Optional[bool]:
    """Accept ``invitation`` for ``user`` inside the caller's transaction.

    The conditional UPDATE marks the invitation used only if it is still open
    and still carries the token the caller looked up; under concurrency only
    one transaction gets rowcount 1. Returns None if somebody else was first
    (caller rolls back), otherwise whether the role was new. Does not commit.
    """
    at = now()
    updated = (
        db.query(Invitation)
        .filter(Invitation.id == invitation.id, Invitation.token_hash == invitation.token_hash,
                Invitation.accepted_at.is_(None), Invitation.revoked_at.is_(None), Invitation.expires_at > at)
        .update({Invitation.accepted_at: at, Invitation.accepted_by: user.id}, synchronize_session=False)
    )
    if updated != 1:
        return None
    granted = grant_role(db, invitation, user)
    if is_link(invitation):
        return granted  # proves no address; other open invitations stay as they are
    if normalize_email(user.email) == normalize_email(invitation.email) and not user.is_verified:
        user.is_verified = True  # the invitation link proves the address
    # Other open invitations of this address for the same role and place are done, too.
    for other in (_same_scope(db.query(Invitation), invitation.role, invitation.league_id, invitation.pub_id)
                  .filter(Invitation.id != invitation.id, func.lower(Invitation.email) == normalize_email(invitation.email),
                          Invitation.accepted_at.is_(None), Invitation.revoked_at.is_(None)).all()):
        if normalize_venue(other.venue) == normalize_venue(invitation.venue):
            other.revoked_at = at
    return granted
