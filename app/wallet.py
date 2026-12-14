"""Team passes for Apple Wallet and Google Wallet (#180).

A player adds their team's pass from the team page (opt-in, one click per
wallet). The pass shows the team, the league, the current season place, the
league points, the rank and the next quiz night, plus a QR code with the
public team page URL. Nothing personal is on the pass or in its QR code.

The content lives in one place, :func:`pass_content`; the Apple (``.pkpass``)
and Google (Generic pass) renderings in ``app.wallet_apple`` and
``app.wallet_google`` only lay it out. :func:`refresh_passes` runs in the
background loop: whenever a pass's content hash changes (new result, new
night planned, team renamed) it pushes the registered iPhones and patches the
Google object, so the pass on the phone follows the league table.

Both wallets are off until configured (see ``docs/integrations/wallet-passes.md``):
Apple needs a Pass Type ID certificate, Google a Wallet issuer + service account.
"""
from __future__ import annotations

import hashlib
import json
import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import List, Optional

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .calendar_feed import local_iso
from .i18n import normalize_language, translate
from .models import League, Team, TeamMembership, User, WalletPass
from .security_config import get_secret_key, sign_value

logger = logging.getLogger(__name__)

# Revoked passes are voided on the phones first, then deleted after this long
# (a phone that was offline still picks up the void when it comes back).
REVOKED_KEEP_DAYS = 7
AUTH_PURPOSE = "wallet-pass"

# KaufDeinQuiz CI (app/static/css/styles.css): forest background, paper text, gold labels.
COLOR_BACKGROUND = (18, 60, 48)
COLOR_FOREGROUND = (250, 246, 233)
COLOR_LABEL = (245, 192, 103)


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def new_serial() -> str:
    # Hex only: valid in Apple URLs and in Google object ids ([A-Za-z0-9._-]).
    return secrets.token_hex(16)


def auth_token(serial: str) -> str:
    """The PassKit ``authenticationToken`` of a pass: derived, so nothing secret is stored."""
    return sign_value(get_secret_key(), AUTH_PURPOSE, serial)[:40]


def apple_enabled() -> bool:
    from .wallet_apple import AppleWalletConfig

    return AppleWalletConfig.from_env() is not None


def google_enabled() -> bool:
    from .wallet_google import GoogleWalletConfig

    return GoogleWalletConfig.from_env() is not None


def base_url() -> str:
    from .base_url import public_base_url

    return public_base_url()


def is_member(db: Session, user_id: int, team_id: int) -> bool:
    return db.query(TeamMembership.id).filter_by(user_id=user_id, team_id=team_id).first() is not None


def can_add(db: Session, user: Optional[User], team: Optional[Team]) -> bool:
    """Only members of a league team can add its pass."""
    return bool(user and team and team.league_id and getattr(user, "is_active", True)
                and is_member(db, user.id, team.id))


def get_or_create(db: Session, user: User, team: Team) -> WalletPass:
    """The player's pass for the team; a removed one is brought back with a new serial."""
    wallet_pass = db.query(WalletPass).filter_by(user_id=user.id, team_id=team.id).first()
    if wallet_pass is not None and wallet_pass.revoked_at is not None:
        # A fresh serial: the voided pass on the phone stays voided, the new one is a new pass.
        db.delete(wallet_pass)
        db.flush()
        wallet_pass = None
    if wallet_pass is None:
        wallet_pass = WalletPass(serial=new_serial(), user_id=user.id, team_id=team.id)
        db.add(wallet_pass)
        try:
            with db.begin_nested():
                db.flush()
        except IntegrityError:  # double click / second replica created it a moment ago
            wallet_pass = db.query(WalletPass).filter_by(user_id=user.id, team_id=team.id).one()
    return wallet_pass


def find_pass(db: Session, serial: str) -> Optional[WalletPass]:
    if not serial or len(serial) > 40:
        return None
    return db.query(WalletPass).filter_by(serial=serial).first()


def user_passes(db: Session, user_id: int, team_id: Optional[int] = None) -> List[WalletPass]:
    query = db.query(WalletPass).filter(WalletPass.user_id == user_id, WalletPass.revoked_at.is_(None))
    if team_id is not None:
        query = query.filter(WalletPass.team_id == team_id)
    return query.all()


def revoke(db: Session, wallet_pass: WalletPass) -> None:
    """Void the pass: the next refresh pushes the void to the phones and Google."""
    if wallet_pass.revoked_at is None:
        wallet_pass.revoked_at = utcnow()


def revoke_user(db: Session, user_id: int) -> int:
    """Account deletion: void all of a user's passes."""
    passes = user_passes(db, user_id)
    for wallet_pass in passes:
        revoke(db, wallet_pass)
    return len(passes)


# --- content -------------------------------------------------------------------------


def _number(value) -> str:
    if value is None:
        return "0"
    value = float(value)
    return str(int(value)) if value.is_integer() else f"{value:.1f}"


def pass_language(user: Optional[User]) -> str:
    return normalize_language(getattr(user, "language", None) or "de")


def pass_content(db: Session, wallet_pass: WalletPass) -> dict:
    """Everything shown on the pass, in the player's language. Team data only."""
    lang = pass_language(wallet_pass.user)

    def _(text: str) -> str:
        return translate(text, lang)

    team: Team = wallet_pass.team
    team_url = f"{base_url()}/teams/{team.id}"
    if wallet_pass.revoked_at is not None:
        return {
            "voided": True,
            "lang": lang,
            "team": team.name,
            "league": "LeagueLedger",
            "team_url": team_url,
            "note": _("This pass was removed. You can delete it from your wallet."),
        }

    from .schedule import upcoming_nights
    from .team_stats import team_overview

    league: Optional[League] = team.league
    overview = team_overview(db, team)
    standing = overview.get("standing")
    rank = overview.get("rank") or {}
    season = overview.get("season")
    pub = getattr(league, "pub", None)
    upcoming = upcoming_nights(db, team.league_id, limit=1) if team.league_id else []
    next_night = upcoming[0] if upcoming else None
    from .night_signups import current_news

    news = current_news(db, team, lang)
    if standing:
        place = f"{standing['rank']}/{overview['table_size']}"
        points = _number(standing["league_points"])
    else:
        place = "–"
        points = "0"
    return {
        "voided": False,
        "lang": lang,
        "team": team.name,
        "league": league.name if league else "LeagueLedger",
        "venue": (pub.name if pub else None) or (league.publisher_name if league else None) or "",
        "season": season.name if season else "",
        "place": place,
        "is_guest": bool(overview.get("is_guest")),
        "points": points,
        "rank": (_(rank["name"]) if rank.get("default") else rank.get("name")) or "",
        "season_nights": len(overview.get("season_nights") or []),
        "wins": overview.get("wins") or 0,
        "next_night": local_iso(next_night.event_date) if next_night else None,
        "next_venue": (next_night.location or "") if next_night else "",
        "team_url": team_url,
        "news": news,
        "labels": {
            "news": _("News"),
            "place": _("Place"),
            "team": _("Team"),
            "points": _("League points"),
            "rank": _("Rank title"),
            "next": _("Next quiz"),
            "none_planned": _("Not planned yet"),
            "nights": _("Nights this season"),
            "wins": _("Wins"),
            "season": _("Season"),
            "venue": _("Venue"),
            "team_page": _("Team page"),
            "privacy": _("Privacy"),
            "privacy_text": _("This pass shows team data only. The QR code links to the public team page. "
                              "Remove the pass on the team page to stop updates."),
            "guest": _("Guest"),
            "new_place": _("New place: %@"),
        },
    }


def content_hash(content: dict) -> str:
    return hashlib.sha256(json.dumps(content, sort_keys=True, default=str).encode()).hexdigest()


# --- background refresh --------------------------------------------------------------


def _still_valid(db: Session, wallet_pass: WalletPass) -> bool:
    user = wallet_pass.user
    team = wallet_pass.team
    return bool(user and team and getattr(user, "is_active", True) and team.league_id
                and is_member(db, user.id, team.id))


def refresh_passes(db: Session, push=None, patch_google=None, team_ids=None, add_google_message=None) -> dict:
    """Recompute every pass; push/patch the ones whose content changed.

    Two app replicas run this loop: the content hash is swapped with a
    compare-and-set UPDATE, so only the replica that wins sends the push.
    ``push(tokens)``, ``patch_google(wallet_pass, content)`` and
    ``add_google_message(wallet_pass, news)`` are injected for tests; by
    default the configured wallets are used. ``team_ids`` limits the round to
    those teams (news just written: no need to wait for the loop).
    """
    from . import wallet_apple, wallet_google

    if push is None:
        push = wallet_apple.push_updates
    if patch_google is None:
        patch_google = wallet_google.patch_object
    if add_google_message is None:
        add_google_message = wallet_google.add_message
    stats = {"checked": 0, "changed": 0, "revoked": 0, "deleted": 0}
    now = utcnow()

    query = db.query(WalletPass)
    if team_ids is not None:
        if not team_ids:
            return stats
        query = query.filter(WalletPass.team_id.in_(list(team_ids)))
    for wallet_pass in query.order_by(WalletPass.id).all():
        stats["checked"] += 1
        if wallet_pass.revoked_at is None and not _still_valid(db, wallet_pass):
            revoke(db, wallet_pass)
            db.commit()
            stats["revoked"] += 1
        if wallet_pass.revoked_at is not None and wallet_pass.revoked_at < now - timedelta(days=REVOKED_KEEP_DAYS):
            db.delete(wallet_pass)
            db.commit()
            stats["deleted"] += 1
            continue
        try:
            content = pass_content(db, wallet_pass)
        except Exception:
            logger.exception("Wallet pass %s: content failed", wallet_pass.id)
            db.rollback()
            continue
        new_hash = content_hash(content)
        old_hash = wallet_pass.content_hash
        if new_hash == old_hash:
            continue
        won = (
            db.query(WalletPass)
            .filter(WalletPass.id == wallet_pass.id,
                    WalletPass.content_hash.is_(None) if old_hash is None else WalletPass.content_hash == old_hash)
            .update({"content_hash": new_hash, "updated_at": now}, synchronize_session=False)
        )
        db.commit()
        if not won:
            continue  # the other replica got there first
        db.refresh(wallet_pass)
        stats["changed"] += 1
        news = content.get("news")
        news_key = news["key"] if news else None
        new_news = news_key is not None and news_key != wallet_pass.news_key
        if news_key != wallet_pass.news_key:
            wallet_pass.news_key = news_key
            db.commit()
        if old_hash is None:
            continue  # first computation: the phone already has exactly this content
        tokens = [device.push_token for device in wallet_pass.devices]
        if wallet_pass.apple and tokens:
            try:
                dead = set(push(tokens) or [])
                for device in list(wallet_pass.devices):
                    if device.push_token in dead:
                        db.delete(device)
                db.commit()
            except Exception:
                logger.exception("Wallet pass %s: Apple push failed", wallet_pass.id)
        if wallet_pass.google:
            try:
                saved = patch_google(wallet_pass, content)
                if saved and new_news:
                    add_google_message(wallet_pass, news)
            except Exception:
                logger.exception("Wallet pass %s: Google update failed", wallet_pass.id)
    return stats


def run_refresh() -> Optional[dict]:
    if not (apple_enabled() or google_enabled()):
        return None
    from .db import SessionLocal

    db = SessionLocal()
    try:
        return refresh_passes(db)
    except Exception:
        logger.exception("Wallet refresh failed")
        db.rollback()
        return None
    finally:
        db.close()
