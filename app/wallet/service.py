"""Wallet passes: creation, revocation, what a pass shows, and refreshes (#180).

Privacy rules (acceptance criteria of #180):

* A pass exists only after its owner opts in on ``/wallet`` (consent box).
* The QR code holds nothing but ``<base>/w/<serial>``: ``serial`` is random
  (``secrets.token_hex``) and says nothing about the user. No e-mail, user id,
  username or login data ever goes into a pass.
* A player pass shows the player's own points and place only while the player
  is listed in the public player table (``app.players._player_hidden``, the
  "points" privacy setting of #215); otherwise it shows the team's numbers.
* Revoking (or deleting the account, or leaving the team) invalidates the
  serial: ``/w/<serial>`` answers 404 and the wallet apps get a voided pass.
"""
from __future__ import annotations

import hashlib
import json
import logging
import secrets
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import List, Optional

from sqlalchemy.orm import Session

from ..i18n import DEFAULT_LANGUAGE, normalize_language, translate
from ..models import Team, TeamMembership, User, WalletPass
from ..security_config import get_base_url
from . import config

logger = logging.getLogger(__name__)

KIND_PLAYER = "player"
KIND_TEAM = "team"
KINDS = (KIND_PLAYER, KIND_TEAM)

# Brand colours of the pass (app/static/css/styles.css: forest, card, gold).
BACKGROUND_RGB = (18, 60, 48)
FOREGROUND_RGB = (255, 252, 239)
LABEL_RGB = (245, 192, 103)
BACKGROUND_HEX = "#123c30"


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def new_serial() -> str:
    """32 random hex characters: valid as Apple serial and Google object id."""
    return secrets.token_hex(16)


def qr_url(wallet_pass: WalletPass) -> str:
    return f"{get_base_url()}/w/{wallet_pass.serial}"


# --------------------------------------------------------------------------- #
# Lifecycle
# --------------------------------------------------------------------------- #

def is_member(db: Session, user_id: int, team_id: int) -> bool:
    return db.query(TeamMembership.team_id).filter(
        TeamMembership.user_id == user_id, TeamMembership.team_id == team_id
    ).first() is not None


def is_valid(db: Session, wallet_pass: Optional[WalletPass]) -> bool:
    """Not revoked, owner active and still in the team, team still active."""
    if wallet_pass is None or wallet_pass.revoked_at is not None:
        return False
    owner, team = wallet_pass.user, wallet_pass.team
    if owner is None or owner.is_active is False or team is None or team.is_active is False:
        return False
    return is_member(db, owner.id, team.id)


def user_passes(db: Session, user: User) -> List[WalletPass]:
    passes = (
        db.query(WalletPass)
        .filter(WalletPass.user_id == user.id, WalletPass.revoked_at.is_(None))
        .order_by(WalletPass.created_at.desc(), WalletPass.id.desc())
        .all()
    )
    return [wallet_pass for wallet_pass in passes if is_valid(db, wallet_pass)]


def find_pass(db: Session, serial: str) -> Optional[WalletPass]:
    if not serial or len(serial) > 64:
        return None
    return db.query(WalletPass).filter(WalletPass.serial == serial).first()


def get_or_create_pass(db: Session, user: User, team: Team, kind: str) -> WalletPass:
    """The owner's active pass of this kind for this team, else a new one (caller commits)."""
    if kind not in KINDS:
        raise ValueError("kind")
    if not is_member(db, user.id, team.id):
        raise PermissionError("not_member")
    existing = (
        db.query(WalletPass)
        .filter(WalletPass.user_id == user.id, WalletPass.team_id == team.id, WalletPass.kind == kind,
                WalletPass.revoked_at.is_(None))
        .first()
    )
    if existing is not None:
        return existing
    wallet_pass = WalletPass(serial=new_serial(), auth_token=secrets.token_hex(24), kind=kind,
                             user_id=user.id, team_id=team.id, created_at=_now(), updated_at=_now())
    db.add(wallet_pass)
    db.flush()
    wallet_pass.content_hash = content_hash(pass_content(db, wallet_pass))
    return wallet_pass


def revoke(db: Session, wallet_pass: WalletPass) -> None:
    """Invalidate the serial (caller commits, then calls ``notify_changed``)."""
    if wallet_pass.revoked_at is None:
        wallet_pass.revoked_at = _now()
        touch(wallet_pass)


def revoke_user_passes(db: Session, user_id: int) -> List[WalletPass]:
    """Account deletion: every pass of the user is revoked (caller commits)."""
    passes = db.query(WalletPass).filter(WalletPass.user_id == user_id, WalletPass.revoked_at.is_(None)).all()
    for wallet_pass in passes:
        revoke(db, wallet_pass)
    return passes


def touch(wallet_pass: WalletPass) -> None:
    """Bump ``updated_at`` strictly forwards (whole seconds: MySQL DATETIME)."""
    now = _now()
    previous = wallet_pass.updated_at
    wallet_pass.updated_at = now if previous is None or now > previous else previous + timedelta(seconds=1)


# --------------------------------------------------------------------------- #
# What the pass shows
# --------------------------------------------------------------------------- #

@dataclass
class PassField:
    key: str
    label: str
    value: str
    change_message: Optional[str] = None


@dataclass
class PassContent:
    """Everything a wallet shows; built only from public data."""
    kind: str
    language: str
    description: str
    header: str  # player display name or team name
    header_label: str
    subheader: str  # league (and season)
    secondary: List[PassField] = field(default_factory=list)
    auxiliary: List[PassField] = field(default_factory=list)
    back: List[PassField] = field(default_factory=list)
    url: str = ""
    voided: bool = False

    def as_dict(self) -> dict:
        def fields(items):
            return [[item.key, item.label, item.value] for item in items]

        return {
            "kind": self.kind, "language": self.language, "description": self.description,
            "header": self.header, "header_label": self.header_label, "subheader": self.subheader,
            "secondary": fields(self.secondary), "auxiliary": fields(self.auxiliary),
            "back": fields(self.back), "url": self.url, "voided": self.voided,
        }


def _number(value) -> str:
    value = float(value or 0)
    return str(int(value)) if value.is_integer() else f"{value:.2f}".rstrip("0").rstrip(".")


def pass_language(wallet_pass: WalletPass) -> str:
    owner = wallet_pass.user
    return normalize_language(getattr(owner, "language", None) or DEFAULT_LANGUAGE)


def standings_for(db: Session, team: Team) -> dict:
    """Season standing of ``team`` and the player table of its league (published nights only)."""
    from ..league_tables import all_time_record, guest_list_on, split_guests
    from ..players import player_standings
    from ..quiz_results import league_standings
    from ..seasons import current_season, season_window

    if not team.league_id:
        return {"season": None, "team": None, "teams": 0, "players": []}
    season = current_season(db, team.league_id)
    window = season_window(season)
    table = league_standings(db, team.league_id, cutoff=window.cutoff, until=window.until)
    record = all_time_record(db, team.league) if guest_list_on(team.league) else None
    regulars, _guests = split_guests(team.league, table, record)
    entry = next((row for row in regulars if row["id"] == team.id and row.get("quiz_nights")), None)
    players = player_standings(db, team.league_id, cutoff=window.cutoff, until=window.until)
    return {"season": season, "team": entry, "teams": len(regulars), "players": players}


def pass_content(db: Session, wallet_pass: WalletPass) -> PassContent:
    lang = pass_language(wallet_pass)

    def _(text: str, **values) -> str:
        message = translate(text, lang)
        return message % values if values else message

    team = wallet_pass.team
    league = team.league if team is not None else None
    subheader = league.name if league is not None else ""
    content = PassContent(
        kind=wallet_pass.kind, language=lang, description="", header="", header_label="",
        subheader=subheader, url=qr_url(wallet_pass),
    )
    if not is_valid(db, wallet_pass):
        content.voided = True
        content.description = _("LeagueLedger pass (revoked)")
        content.header = team.name if team is not None else "LeagueLedger"
        content.header_label = _("Team")
        content.back = [PassField("info", _("Revoked"),
                                  _("This pass was revoked. Its QR code no longer works."))]
        return content

    standings = standings_for(db, team)
    season = standings["season"]
    team_row = standings["team"]
    if season is not None:
        content.subheader = f"{subheader} · {season.name}" if subheader else season.name

    team_points = PassField("points", _("League points"), _number(team_row["league_points"]) if team_row else "0",
                            change_message=_("League points: %@"))
    team_place = PassField(
        "place", _("Place"),
        f"{team_row['rank']} / {standings['teams']}" if team_row and team_row.get("rank") else "–",
        change_message=_("Place: %@"),
    )

    if wallet_pass.kind == KIND_TEAM:
        content.description = _("LeagueLedger team pass")
        content.header = team.name
        content.header_label = _("Team")
        content.secondary = [PassField("league", _("League"), subheader)] if subheader else []
        content.auxiliary = [team_points, team_place]
    else:
        owner = wallet_pass.user
        content.description = _("LeagueLedger player pass")
        content.header = owner.display_name
        content.header_label = _("Player")
        content.secondary = [PassField("team", _("Team"), team.name)]
        if subheader:
            content.secondary.append(PassField("league", _("League"), subheader))
        player_row = next((row for row in standings["players"] if row.get("user_id") == owner.id), None)
        if player_row is not None:
            content.auxiliary = [
                PassField("points", _("Your league points"), _number(player_row["league_points"]),
                          change_message=_("League points: %@")),
                PassField("place", _("Player table"), f"{player_row['rank']} / {len(standings['players'])}",
                          change_message=_("Place: %@")),
            ]
        else:
            team_points.key = "team_points"
            team_points.label = _("Team league points")
            team_place.key = "team_place"
            team_place.label = _("Team place")
            content.auxiliary = [team_points, team_place]

    content.back = [
        PassField("page", _("Public page"), content.url),
        PassField("privacy", _("Privacy"),
                  _("The QR code only contains a random link to this pass's public page, never your e-mail "
                    "or account. You can revoke the pass at any time under %(url)s.",
                    url=f"{get_base_url()}/wallet")),
        PassField("updated", _("Points"), _("Points update automatically after every published quiz night.")),
    ]
    return content


def content_hash(content: PassContent) -> str:
    return hashlib.sha256(json.dumps(content.as_dict(), sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def refresh(db: Session, wallet_pass: WalletPass) -> bool:
    """Recompute the content; bump ``updated_at`` when it changed (caller commits)."""
    digest = content_hash(pass_content(db, wallet_pass))
    if digest == wallet_pass.content_hash:
        return False
    wallet_pass.content_hash = digest
    touch(wallet_pass)
    return True


# --------------------------------------------------------------------------- #
# Push to the wallets after points changed
# --------------------------------------------------------------------------- #

def notify_changed(db: Session, passes: List[WalletPass]) -> None:
    """Tell Apple devices and Google about changed passes (best effort, never raises)."""
    for wallet_pass in passes:
        try:
            if config.apple_enabled() and wallet_pass.registrations:
                from .apple import push_update

                push_update(config.apple_config(), [r.push_token for r in wallet_pass.registrations])
            if config.google_enabled():
                from .google import patch_object

                patch_object(config.google_config(), db, wallet_pass)
        except Exception:  # noqa: BLE001 - a wallet hiccup must never break result entry
            logger.warning("Wallet update for a pass failed", exc_info=True)


def refresh_league(db: Session, league_id: int) -> int:
    """Recompute every active pass of ``league_id``'s teams; push the changed ones."""
    passes = (
        db.query(WalletPass)
        .join(Team, Team.id == WalletPass.team_id)
        .filter(Team.league_id == league_id, WalletPass.revoked_at.is_(None))
        .all()
    )
    changed = [wallet_pass for wallet_pass in passes if refresh(db, wallet_pass)]
    if changed:
        db.commit()
        notify_changed(db, changed)
    return len(changed)


def _refresh_in_background(league_id: int) -> None:
    from ..db import SessionLocal

    db = SessionLocal()
    try:
        refresh_league(db, league_id)
    except Exception:  # noqa: BLE001
        logger.warning("Wallet refresh of a league failed", exc_info=True)
        db.rollback()
    finally:
        db.close()


def schedule_league_refresh(league_id: Optional[int]) -> None:
    """After results were committed: refresh that league's passes in a thread.

    A no-op while no wallet is configured, so result entry never waits for it.
    """
    if not league_id or not config.wallet_enabled():
        return
    threading.Thread(target=_refresh_in_background, args=(league_id,), daemon=True,
                     name="wallet-refresh").start()


def notify_in_background(pass_ids: List[int]) -> None:
    """Revocations: push the voided passes without holding up the request."""
    if not pass_ids or not config.wallet_enabled():
        return

    def run():
        from ..db import SessionLocal

        db = SessionLocal()
        try:
            notify_changed(db, db.query(WalletPass).filter(WalletPass.id.in_(pass_ids)).all())
        finally:
            db.close()

    threading.Thread(target=run, daemon=True, name="wallet-notify").start()
