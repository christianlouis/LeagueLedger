"""Player privacy (issue #215): display names, data export, name removal.

* ``validate_display_name`` checks the public name a user picks in the profile.
* ``export_user_data`` builds the JSON a user downloads from the profile
  (their own data only, never other people's e-mail addresses).
* ``anonymise_player_rows`` removes the user's name from every quiz night when
  the account is deleted, keeping the rows so team results stay intact.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime, timezone
from typing import Dict, Iterable, List, Optional, Set, Tuple

from sqlalchemy import func, or_
from sqlalchemy.orm import Session, joinedload

from .models import (
    Event,
    EventAttendee,
    EventPlayer,
    EventResult,
    LeagueQuizmaster,
    NightMailDelivery,
    PubPublican,
    QRRedemption,
    TeamJoinRequest,
    TeamMembership,
    User,
    UserPoints,
    VenuePublican,
    WalletPass,
)
from .players import clean_name, deleted_name_key, name_key

DISPLAY_NAME_MIN_LENGTH = 2
DISPLAY_NAME_MAX_LENGTH = 40
# Latin letters only (ASCII, Latin-1 such as ä ö ü ß é ñ, Latin Extended-A such
# as ł ő š), digits, spaces and a few name punctuation marks. Other scripts are
# left out on purpose: Cyrillic "а" or Greek "ο" look like Latin letters and
# would let someone pose as another player.
_DISPLAY_NAME_RE = re.compile(r"^[A-Za-z0-9\u00C0-\u00D6\u00D8-\u00F6\u00F8-\u017F .'\-]+$")
# Names the anonymised accounts use; nobody may pose as one (compared without
# case, spaces and punctuation, so "Deleted User", "deleted.user" and
# "deleted_user_7" are all caught).
_RESERVED_COMPACT = ("deleteduser", "deletedaccount", "geloschternutzer", "geloschterbenutzer",
                     "geloeschternutzer", "geloeschterbenutzer")

EXPORT_FORMAT_VERSION = 1


def _compact(value: str) -> str:
    """Lower-case letters and digits only, accents stripped ("Gelöschter N." -> "geloschtern")."""
    decomposed = unicodedata.normalize("NFKD", value.casefold())
    return "".join(char for char in decomposed if char.isalnum() and not unicodedata.combining(char))


def _name_taken(db: Session, text: str, user: Optional[User]) -> bool:
    """Is ``text`` (ignoring case and spaces) another user's username or display name?"""
    key = name_key(text).replace(" ", "")
    if not key:
        return False
    candidates = {key, text.lower().replace(" ", "")}

    def squashed(column):
        return func.replace(func.lower(column), " ", "")

    query = db.query(User.id).filter(
        or_(squashed(User.username).in_(candidates), squashed(User.chosen_display_name).in_(candidates))
    )
    if user is not None and user.id is not None:
        query = query.filter(User.id != user.id)
    return query.first() is not None


def validate_display_name(
    value: Optional[str], db: Optional[Session] = None, user: Optional[User] = None
) -> Tuple[Optional[str], Optional[str]]:
    """``(clean_name, None)`` or ``(None, error_msgid)``.

    An empty value is valid and means "use my username" (``clean_name`` None).
    With ``db``, a name that (ignoring case and spaces) is another user's
    username or display name is refused; ``user`` is the one choosing it.
    """
    text = unicodedata.normalize("NFC", " ".join((value or "").split()))
    if not text:
        return None, None
    if len(text) < DISPLAY_NAME_MIN_LENGTH:
        return None, "The display name must be at least 2 characters long."
    if len(text) > DISPLAY_NAME_MAX_LENGTH:
        return None, "The display name can be at most 40 characters long."
    if not _DISPLAY_NAME_RE.match(text):
        return None, "The display name may only contain letters, numbers, spaces, dots, hyphens and apostrophes."
    compact = _compact(text)
    if any(reserved in compact for reserved in _RESERVED_COMPACT):
        return None, "This display name is not available."
    if db is not None and _name_taken(db, text, user):
        return None, "This display name is not available."
    return text, None


def set_points_visibility(user: User, visible: bool) -> None:
    """Show or hide the user in the player table (privacy setting "points")."""
    settings = dict(user.get_privacy_settings() or {})
    settings["points"] = "public" if visible else "private"
    user.privacy_settings = settings  # new dict, so the JSON column is marked dirty


def shows_in_player_table(user: User) -> bool:
    return (user.get_privacy_settings() or {}).get("points", "public") == "public"


# --- data export -----------------------------------------------------------------

def _iso(value) -> Optional[str]:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return value


def _night_results(db: Session, event_ids: Iterable[int]) -> Dict[Tuple[int, int], Tuple[float, int]]:
    """``{(event_id, team_id): (quiz_points, placement)}`` of published nights.

    Drafts are left out: their results are not public yet, not even for the
    teams that played.
    """
    from .quiz_results import night_ranks, published_only

    ids = sorted(set(event_ids))
    if not ids:
        return {}
    rows: Dict[int, List[tuple]] = {}
    for event_id, team_id, points, tiebreak in (
        db.query(EventResult.event_id, EventResult.team_id, EventResult.points, EventResult.tiebreak)
        .join(Event, Event.id == EventResult.event_id)
        .filter(EventResult.event_id.in_(ids))
        .filter(published_only())
        .all()
    ):
        rows.setdefault(event_id, []).append((team_id, points, tiebreak))
    outcome: Dict[Tuple[int, int], Tuple[float, int]] = {}
    for event_id, entries in rows.items():
        ranks = night_ranks([(points, tiebreak) for _, points, tiebreak in entries])
        for (team_id, points, _), rank in zip(entries, ranks, strict=True):
            outcome[(event_id, team_id)] = (points, rank)
    return outcome


def _event_info(event: Optional[Event]) -> dict:
    if event is None:
        return {}
    return {
        "event_id": event.id,
        "event_name": event.name,
        "event_date": _iso(event.event_date),
        "location": event.location,
        "league": event.league.name if event.league else None,
        "status": event.status,
    }


def export_user_data(db: Session, user: User) -> dict:
    """Everything stored about ``user``, as a JSON-serialisable dict.

    Contains the account, memberships, quiz nights the user is listed for,
    the results of the user's teams per night and the privacy settings.
    Other people only appear as team names; never with names or e-mails.
    """
    memberships = (
        db.query(TeamMembership).options(joinedload(TeamMembership.team))
        .filter(TeamMembership.user_id == user.id).all()
    )
    team_ids = {m.team_id for m in memberships}
    players = (
        db.query(EventPlayer)
        .options(joinedload(EventPlayer.event).joinedload(Event.league), joinedload(EventPlayer.team))
        .filter(EventPlayer.user_id == user.id)
        .all()
    )
    results = []
    if team_ids:
        results = (
            db.query(EventResult)
            .options(joinedload(EventResult.event).joinedload(Event.league), joinedload(EventResult.team))
            .filter(EventResult.team_id.in_(team_ids))
            .all()
        )
    outcome = _night_results(db, [p.event_id for p in players] + [r.event_id for r in results])
    results = [r for r in results if (r.event_id, r.team_id) in outcome]

    providers = [user.oauth_provider] if user.oauth_provider else []
    providers += sorted((user.additional_oauth_providers or {}).keys())

    return {
        "format_version": EXPORT_FORMAT_VERSION,
        "exported_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "account": {
            "id": user.id,
            "username": user.username,
            "display_name": user.chosen_display_name,
            "email": user.email,
            "first_name": user.first_name,
            "last_name": user.last_name,
            "picture": user.picture,
            "is_verified": bool(user.is_verified),
            "created_at": _iso(user.created_at),
            "last_login": _iso(user.last_login),
            "login_providers": sorted(set(providers)),
        },
        "privacy_settings": user.get_privacy_settings(),
        "night_mail": {
            "opted_in": bool(user.night_mail_opt_in),
            "opted_in_at": _iso(user.night_mail_opt_in_at),
            "opted_in_source": user.night_mail_opt_in_source,
            "consent_wording_version": user.night_mail_opt_in_version,
            "mails_sent_for_event_ids": sorted(
                row.event_id for row in db.query(NightMailDelivery).filter(NightMailDelivery.user_id == user.id)
                if row.status == "sent"
            ),
        },
        "team_memberships": [
            {
                "team_id": m.team_id,
                "team": m.team.name if m.team else None,
                "is_captain": bool(m.is_captain),
                "is_admin": bool(m.is_admin),
                "joined_at": _iso(m.joined_at),
            }
            for m in memberships
        ],
        "team_join_requests": [
            {"team_id": r.team_id, "status": r.status, "message": r.message, "created_at": _iso(r.created_at)}
            for r in db.query(TeamJoinRequest).filter(TeamJoinRequest.user_id == user.id).all()
        ],
        "quiz_nights_played": [
            {
                **_event_info(p.event),
                "team": p.team.name if p.team else None,
                "listed_as": p.name,
                "source": p.source,
                "team_quiz_points": outcome.get((p.event_id, p.team_id), (None, None))[0],
                "team_placement": outcome.get((p.event_id, p.team_id), (None, None))[1],
            }
            for p in sorted(players, key=lambda p: (p.event.event_date if p.event else datetime.min))
        ],
        "team_results": [
            {
                **_event_info(r.event),
                "team": r.team.name if r.team else None,
                "quiz_points": r.points,
                "placement": outcome[(r.event_id, r.team_id)][1],
            }
            for r in sorted(results, key=lambda r: (r.event.event_date if r.event else datetime.min))
        ],
        "wallet_passes": [
            {"kind": w.kind, "team_id": w.team_id, "team": w.team.name if w.team else None,
             "created_at": _iso(w.created_at), "revoked_at": _iso(w.revoked_at),
             "registered_devices": len(w.registrations)}
            for w in db.query(WalletPass).filter(WalletPass.user_id == user.id).all()
        ],
        "events_attended": [
            {"event_id": a.event_id, "check_in_time": _iso(a.check_in_time)}
            for a in db.query(EventAttendee).filter(EventAttendee.user_id == user.id).all()
        ],
        "qr_redemptions": [
            {"code": r.code, "team_id": r.team_id, "league_id": r.league_id, "points": r.points,
             "redeemed_at": _iso(r.redeemed_at)}
            for r in db.query(QRRedemption).filter(QRRedemption.user_id == user.id).all()
        ],
        "points": [
            {"points": p.points, "reason": p.reason, "awarded_at": _iso(p.awarded_at)}
            for p in db.query(UserPoints).filter(UserPoints.user_id == user.id).all()
        ],
        "roles": {
            "is_admin": bool(user.is_admin),
            "quizmaster": [
                {"league_id": q.league_id, "venue": q.venue}
                for q in db.query(LeagueQuizmaster).filter(LeagueQuizmaster.user_id == user.id).all()
            ],
            "venue_publican": [
                {"league_id": v.league_id, "venue": v.venue}
                for v in db.query(VenuePublican).filter(VenuePublican.user_id == user.id).all()
            ],
            "pub_publican": [
                {"pub_id": p.pub_id}
                for p in db.query(PubPublican).filter(PubPublican.user_id == user.id).all()
            ],
        },
    }


# --- account deletion ------------------------------------------------------------

def user_name_keys(user: User) -> Set[str]:
    """Normalised names under which a quizmaster may have typed this user."""
    candidates = [user.username, user.chosen_display_name]
    full_name = clean_name(f"{user.first_name or ''} {user.last_name or ''}")
    candidates.append(full_name)
    return {name_key(value) for value in candidates if value and name_key(value)}


def anonymise_player_rows(db: Session, user: User, anonymous_name: str) -> None:
    """Remove the user's name from every quiz night (account deletion).

    Must run *before* the account's names are overwritten.

    * Rows linked to the user keep team and night (results stay intact), but
      the name becomes ``anonymous_name`` and the key a one-way hash, so a
      re-sent roster does not publish the name again.
    * On nights the user was checked into, typed rows of the *same team*
      under the user's username, display name or full name are the same
      person listed twice: they are turned into the same kind of tombstone
      and linked to the deleted (inactive, hence hidden) account. A namesake
      at another table that night is a different person and keeps the row.
    * Typed rows on other nights are left alone: a name alone does not prove
      it was this person, and public pages only show "Anna M." anyway.
    """
    keys = user_name_keys(user)
    linked = db.query(EventPlayer).filter(EventPlayer.user_id == user.id).all()
    night_teams = {(player.event_id, player.team_id) for player in linked if player.team_id is not None}
    for player in linked:
        player.name = anonymous_name
        if not player.name_key.startswith("#deleted:"):
            player.name_key = deleted_name_key(player.name_key)
    if night_teams and keys:
        typed = (
            db.query(EventPlayer)
            .filter(EventPlayer.event_id.in_({event_id for event_id, _ in night_teams}),
                    EventPlayer.user_id.is_(None),
                    EventPlayer.name_key.in_(keys))
            .all()
        )
        for player in typed:
            if (player.event_id, player.team_id) not in night_teams:
                continue
            player.name = anonymous_name
            player.name_key = deleted_name_key(player.name_key)
            player.user_id = user.id
    db.flush()
