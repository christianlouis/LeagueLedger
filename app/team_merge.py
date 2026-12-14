"""Recognise the same team across quiz nights: aliases, look-alike names, merging.

On paper the same team writes its name differently from night to night
("Quizzly Bears", "Quizzly Bärs", "The Quizzly Bears"). Without help the
year table falls apart into several half-teams. This module

* normalises names (``name_key``) so trivial differences never create a team,
* suggests existing teams for a new name that looks alike (``similar_teams``),
* merges two teams into one (``merge_teams``) and remembers the old spelling
  as an alias, so the next night books the right team automatically.
"""
from __future__ import annotations

import unicodedata
from difflib import SequenceMatcher
from typing import List, Optional

from sqlalchemy.orm import Session

from .models import (
    EventPlayer,
    EventResult,
    QRCode,
    QRRedemption,
    Team,
    TeamAchievement,
    TeamAlias,
    TeamJoinRequest,
    TeamMembership,
)

SIMILARITY_THRESHOLD = 0.82
_ARTICLES = ("the ", "die ", "der ", "das ", "team ")
_UMLAUTS = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})


class TeamMergeError(ValueError):
    """Raised when two teams cannot be merged."""


def name_key(name: Optional[str]) -> str:
    """Normalised spelling: case, umlauts, accents, articles and punctuation ignored."""
    # NFC first, so a combining diaeresis ("a" + U+0308) is transliterated like "ä".
    text = unicodedata.normalize("NFC", " ".join((name or "").split())).casefold().translate(_UMLAUTS)
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    for article in _ARTICLES:
        if text.startswith(article):
            text = text[len(article):]
            break
    # Drop punctuation and spaces only; real letters of any script stay distinct.
    return "".join(ch for ch in text if ch.isalnum())[:100]


def similarity(a: str, b: str) -> float:
    key_a, key_b = name_key(a), name_key(b)
    if not key_a or not key_b:
        return 0.0
    if key_a == key_b:
        return 1.0
    return SequenceMatcher(None, key_a, key_b).ratio()


def find_by_alias(db: Session, league_id: int, name: str) -> Optional[Team]:
    """The team a normalised spelling or a stored alias points to, if any."""
    key = name_key(name)
    if not key:
        return None
    alias = db.query(TeamAlias).filter(TeamAlias.league_id == league_id, TeamAlias.name_key == key).first()
    if alias is not None and alias.team is not None:
        return alias.team
    # Aliases stored with an older key rule: compare against their spelling.
    for alias in db.query(TeamAlias).filter(TeamAlias.league_id == league_id).all():
        if alias.team is not None and name_key(alias.name) == key:
            return alias.team
    for team in db.query(Team).filter(Team.league_id == league_id).all():
        if name_key(team.name) == key:
            return team
    return None


def similar_teams(db: Session, league_id: int, name: str, limit: int = 3,
                  threshold: float = SIMILARITY_THRESHOLD) -> List[Team]:
    """Existing teams of the league whose name looks like ``name``, best first."""
    candidates = []
    for team in db.query(Team).filter(Team.league_id == league_id, Team.is_active != False).all():  # noqa: E712
        score = similarity(name, team.name)
        if score >= threshold:
            candidates.append((score, team))
    candidates.sort(key=lambda pair: (-pair[0], pair[1].name.casefold()))
    return [team for _, team in candidates[:limit]]


def add_alias(db: Session, team: Team, name: str) -> None:
    key = name_key(name)
    if not key or name_key(team.name) == key:
        return
    existing = db.query(TeamAlias).filter(TeamAlias.league_id == team.league_id, TeamAlias.name_key == key).first()
    if existing is not None:
        existing.team_id = team.id
        existing.name = name[:100]
        return
    db.add(TeamAlias(league_id=team.league_id, team_id=team.id, name=name[:100], name_key=key))


def merge_teams(db: Session, source: Team, target: Team) -> Team:
    """Move everything of ``source`` to ``target`` and delete ``source`` (caller commits).

    Results, players, QR redemptions, achievements and members move over.
    Refused when both teams played the same quiz night, because one of the
    two results would have to be thrown away; fix that night first.
    """
    if source.id == target.id:
        raise TeamMergeError("same_team")
    if source.league_id != target.league_id:
        raise TeamMergeError("different_league")

    target_events = {row[0] for row in db.query(EventResult.event_id).filter(EventResult.team_id == target.id)}
    clash = (
        db.query(EventResult)
        .filter(EventResult.team_id == source.id, EventResult.event_id.in_(target_events))
        .first()
        if target_events else None
    )
    if clash is not None:
        raise TeamMergeError(f"same_night:{clash.event.name if clash.event else clash.event_id}")

    db.query(EventResult).filter(EventResult.team_id == source.id).update(
        {EventResult.team_id: target.id}, synchronize_session=False)
    db.query(EventPlayer).filter(EventPlayer.team_id == source.id).update(
        {EventPlayer.team_id: target.id}, synchronize_session=False)
    db.query(QRCode).filter(QRCode.redeemed_at_team == source.id).update(
        {QRCode.redeemed_at_team: target.id}, synchronize_session=False)
    # Winner cards (#261) registered by the source now belong to the target.
    db.query(QRCode).filter(QRCode.bound_team_id == source.id).update(
        {QRCode.bound_team_id: target.id}, synchronize_session=False)
    db.query(TeamAchievement).filter(TeamAchievement.team_id == source.id).update(
        {TeamAchievement.team_id: target.id}, synchronize_session=False)

    # A QR code counts once per team: the target's row keeps the team credit.
    # The duplicate is detached from the team, not deleted, so the user's own
    # points and the once-per-user guard (and the audit trail) stay intact.
    target_codes = {row[0] for row in db.query(QRRedemption.qr_code_id).filter(
        QRRedemption.team_id == target.id, QRRedemption.qr_code_id.isnot(None))}
    for redemption in db.query(QRRedemption).filter(QRRedemption.team_id == source.id).all():
        if redemption.qr_code_id is not None and redemption.qr_code_id in target_codes:
            redemption.team_id = None
        else:
            redemption.team_id = target.id

    member_ids = {row[0] for row in db.query(TeamMembership.user_id).filter(TeamMembership.team_id == target.id)}
    for membership in db.query(TeamMembership).filter(TeamMembership.team_id == source.id).all():
        if membership.user_id in member_ids:
            db.delete(membership)
        else:
            membership.team_id = target.id
            membership.is_captain = False
    db.query(TeamJoinRequest).filter(TeamJoinRequest.team_id == source.id).delete(synchronize_session=False)
    # Night sign-ups move over (one per night); the source's own news go.
    from .models import TeamNightSignup, WalletNews
    target_nights = {row[0] for row in db.query(TeamNightSignup.event_id).filter(
        TeamNightSignup.team_id == target.id)}
    for signup in db.query(TeamNightSignup).filter(TeamNightSignup.team_id == source.id).all():
        if signup.event_id in target_nights:
            db.delete(signup)
        else:
            signup.team_id = target.id
            target_nights.add(signup.event_id)
    db.query(WalletNews).filter(WalletNews.team_id == source.id).delete(synchronize_session=False)
    if target.owner_id is None and source.owner_id is not None:
        # The inherited owner must be able to manage the team, which checks
        # for a captain membership, not just owner_id.
        target.owner_id = source.owner_id
        db.flush()
        owner_membership = db.query(TeamMembership).filter(
            TeamMembership.team_id == target.id, TeamMembership.user_id == source.owner_id).first()
        if owner_membership is None:
            db.add(TeamMembership(user_id=source.owner_id, team_id=target.id, is_captain=True))
        else:
            owner_membership.is_captain = True

    for alias in db.query(TeamAlias).filter(TeamAlias.team_id == source.id).all():
        alias.team_id = target.id
    db.flush()
    source_name = source.name
    # Forget collections loaded before the move (e.g. ``members``), so the
    # delete-orphan cascade cannot take the moved rows with it.
    db.expire(source)
    db.delete(source)
    db.flush()
    add_alias(db, target, source_name)
    db.flush()
    return target
