"""Individual players: who played for which team on which quiz night.

Teams at a pub quiz are fluid: some always play in the same line-up, others
change every week. ``EventPlayer`` ties a player to a team *per quiz night*,
so the player table can credit each player with the league points their team
earned on the nights they actually played - whichever team that was.
"""
from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Dict, Iterable, List, Optional, Sequence

from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload

from .models import Event, EventPlayer, EventResult, League, User

MAX_PLAYERS_PER_TEAM = 20
MAX_NAME_LENGTH = 100
PLAYER_SEPARATORS = (",", ";", "\n")


def clean_name(value: Optional[str]) -> str:
    return " ".join((value or "").split())[:MAX_NAME_LENGTH]


def name_key(value: Optional[str]) -> str:
    return clean_name(value).casefold()


DELETED_KEY_PREFIX = "#deleted:"


def deleted_name_key(key: str) -> str:
    """Placeholder key for the player row of a deleted account.

    The original name is not kept; only a one-way hash of it, so a later roster
    that still lists the person (a corrected webhook delivery) is recognised
    and not re-published as an unlinked player.
    """
    return DELETED_KEY_PREFIX + hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]


def public_player_name(value: Optional[str]) -> str:
    """How a typed-in name (no account behind it) is shown in public.

    The quizmaster may type full names, but the person never agreed to be
    listed: public pages only show the first name and the initial of the last
    one ("Anna Maria Müller" -> "Anna M."). A single word stays as it is.
    """
    words = clean_name(value).split(" ")
    if len(words) < 2:
        return words[0] if words else ""
    initial = next((char for char in words[-1] if char.isalnum()), "")
    return f"{words[0]} {initial.upper()}." if initial else words[0]


def parse_player_names(value) -> List[str]:
    """Split "Anna, Ben; Chris" (or a list) into clean, de-duplicated names."""
    if value is None:
        return []
    if isinstance(value, str):
        text = value
        for separator in PLAYER_SEPARATORS[1:]:
            text = text.replace(separator, PLAYER_SEPARATORS[0])
        parts: Iterable[str] = text.split(PLAYER_SEPARATORS[0])
    else:
        parts = value
    names: List[str] = []
    seen = set()
    for part in parts:
        name = clean_name(str(part) if part is not None else "")
        if not name or name.casefold() in seen:
            continue
        seen.add(name.casefold())
        names.append(name)
    return names


def find_user_for_name(db: Session, name: str) -> Optional[User]:
    """A registered user whose username matches ``name`` (case-insensitive)."""
    if not name:
        return None
    return db.query(User).filter(func.lower(User.username) == name.casefold()).first()


SELF_REGISTERED = ("checkin", "qr", "sheet")  # "sheet": team card check-in (app.sheet_codes)


def _player_hidden(user: Optional[User]) -> bool:
    """Linked players are listed only if their points are explicitly public.

    The player table is anonymous (leaderboard, embed, JSON API), so every
    other setting ("friends", "private", anything unknown) and every
    deactivated or deleted account is left out.
    """
    if user is None:
        return False
    if user.is_active is False:
        return True
    try:
        setting = (user.get_privacy_settings() or {}).get("points", "public")
    except Exception:  # pragma: no cover - malformed JSON in the column
        return True
    return setting != "public"


def book_manual_players(
    db: Session,
    event: Event,
    team_players: Sequence[tuple],
    source: str,
    result_team_ids: Optional[Iterable[int]] = None,
) -> None:
    """Replace the typed-in rosters of the teams in ``team_players``.

    ``team_players`` is a list of ``(team_id, [names])`` for the teams whose
    roster was sent; teams that are not listed keep their typed players
    (a webhook may send ``players`` for some teams only). Players who checked
    in or claimed a QR code themselves are always kept; if the quizmaster lists
    the same person, the quizmaster's team assignment wins. With
    ``result_team_ids``, typed players of teams that no longer have a result
    that night are removed.
    """
    replaced_teams = {team_id for team_id, _ in team_players}
    result_teams = set(result_team_ids) if result_team_ids is not None else None
    existing = db.query(EventPlayer).filter(EventPlayer.event_id == event.id).all()
    by_key = {player.name_key: player for player in existing}
    wanted: Dict[str, tuple] = {}
    for team_id, names in team_players:
        for name in names[:MAX_PLAYERS_PER_TEAM]:
            key = name_key(name)
            if key and key not in wanted:
                wanted[key] = (team_id, name)

    for key, player in by_key.items():
        if key in wanted or player.source in SELF_REGISTERED:
            continue
        team_gone = result_teams is not None and player.team_id not in result_teams
        if player.team_id in replaced_teams or team_gone:
            db.delete(player)
    db.flush()

    for key, (team_id, name) in wanted.items():
        if deleted_name_key(key) in by_key:
            continue  # the person deleted their account; never re-publish the name
        player = by_key.get(key)
        if player is not None:
            player.team_id = team_id
            if player.source not in SELF_REGISTERED:
                player.name = name
            continue
        user = find_user_for_name(db, name)
        if user is not None and db.query(EventPlayer.id).filter(
            EventPlayer.event_id == event.id, EventPlayer.user_id == user.id
        ).first():
            continue
        db.add(EventPlayer(
            event_id=event.id,
            team_id=team_id,
            user_id=user.id if user else None,
            name=user.username if user else name,
            name_key=name_key(user.username) if user else key,
            source=source,
        ))
    db.flush()


def record_user_attendance(db: Session, event: Event, user: User, team_id: int, source: str) -> EventPlayer:
    """Mark ``user`` as playing for ``team_id`` at ``event`` (QR check-in or QR claim).

    Idempotent; a second check-in for another team moves the player.
    """
    player = (
        db.query(EventPlayer)
        .filter(EventPlayer.event_id == event.id, EventPlayer.user_id == user.id)
        .first()
    )
    if player is None:
        player = (
            db.query(EventPlayer)
            .filter(EventPlayer.event_id == event.id, EventPlayer.name_key == name_key(user.username))
            .first()
        )
    full_name = clean_name(f"{user.first_name or ''} {user.last_name or ''}")
    if player is None and full_name and " " in full_name:
        # The quizmaster may have typed the user's real name. Only an unlinked
        # row of the very team the user checks in with is taken over, and only
        # under the account's first and last name: a freely chosen display
        # name must not let anyone claim a teammate's row.
        player = (
            db.query(EventPlayer)
            .filter(EventPlayer.event_id == event.id,
                    EventPlayer.user_id.is_(None),
                    EventPlayer.team_id == team_id,
                    EventPlayer.name_key == name_key(full_name))
            .first()
        )
    if player is None:
        player = EventPlayer(event_id=event.id, user_id=user.id, name=user.username,
                             name_key=name_key(user.username), source=source, team_id=team_id)
        db.add(player)
    else:
        player.user_id = user.id
        player.team_id = team_id
        # Now self-registered: a later results save must not drop this player.
        player.source = source
    db.flush()
    return player


def event_team_players(event: Event) -> Dict[int, List[str]]:
    players: Dict[int, List[str]] = {}
    for player in event.players:
        players.setdefault(player.team_id, []).append(player.name)
    return players


def player_standings(
    db: Session,
    league_id: int,
    cutoff: Optional[datetime] = None,
    until: Optional[datetime] = None,
    venue: Optional[str] = None,
    full_names: bool = False,
) -> List[dict]:
    """Individual table: every player gets their team's result of each night they played.

    Linked players appear under their display name. Typed-in names are
    shortened to "Anna M." (see ``public_player_name``) unless ``full_names``
    is set, which only management views with quizmaster rights may do.

    League points come from the team's placement that night (same table as the
    team standings), quiz points are the team's quiz points. Ties: quiz points,
    then wins, then fewer nights (a better average), then name.
    """
    from .quiz_results import night_ranks, placement_table, points_for_placement, published_only

    league = db.get(League, league_id)
    table = placement_table(league)

    result_query = (
        db.query(EventResult.event_id, EventResult.team_id, EventResult.points, EventResult.tiebreak)
        .join(Event, Event.id == EventResult.event_id)
        .filter(Event.league_id == league_id)
        .filter(published_only())
    )
    player_query = (
        db.query(EventPlayer)
        .options(joinedload(EventPlayer.user), joinedload(EventPlayer.team))
        .join(Event, Event.id == EventPlayer.event_id)
        .filter(Event.league_id == league_id)
    )
    for_filters = []
    if cutoff:
        for_filters.append(Event.event_date >= cutoff)
    if until:
        for_filters.append(Event.event_date < until)
    if venue:
        for_filters.append(func.lower(func.trim(Event.location)) == venue.strip().lower())
    if for_filters:
        result_query = result_query.filter(*for_filters)
        player_query = player_query.filter(*for_filters)

    nights: Dict[int, List[tuple]] = {}
    for event_id, team_id, points, tiebreak in result_query.all():
        nights.setdefault(event_id, []).append((team_id, float(points or 0), tiebreak))
    outcome: Dict[tuple, tuple] = {}
    for event_id, rows in nights.items():
        placements = night_ranks([(points, tiebreak) for _, points, tiebreak in rows])
        for (team_id, points, _), placement in zip(rows, placements, strict=True):
            outcome[(event_id, team_id)] = (points_for_placement(table, placement), points, placement)

    players: Dict[str, dict] = {}
    for player in player_query.all():
        result = outcome.get((player.event_id, player.team_id))
        if result is None:
            continue  # checked in, but no result booked (yet) for the team that night
        if _player_hidden(player.user):
            continue
        key = f"u{player.user_id}" if player.user_id else f"n{player.name_key}"
        # Linked players always show their *current* display name, so renamed
        # and anonymised accounts never leak an old name from the snapshot.
        if player.user is not None:
            display_name = player.user.display_name
        else:
            display_name = player.name if full_names else public_player_name(player.name)
        entry = players.setdefault(key, {
            "key": key,
            "name": display_name,
            "user_id": player.user_id,
            "league_points": 0.0,
            "quiz_points": 0.0,
            "wins": 0,
            "quiz_nights": 0,
            "teams": {},
            "_events": set(),
        })
        if player.event_id in entry["_events"]:
            continue
        entry["_events"].add(player.event_id)
        league_points, quiz_points, placement = result
        entry["league_points"] += league_points
        entry["quiz_points"] += quiz_points
        entry["wins"] += 1 if placement == 1 else 0
        entry["quiz_nights"] += 1
        team_name = player.team.name if player.team else "?"
        entry["teams"][team_name] = entry["teams"].get(team_name, 0) + 1

    def _number(value):
        value = float(value or 0)
        return int(value) if value.is_integer() else round(value, 2)

    standings = []
    for entry in players.values():
        entry.pop("_events")
        teams = sorted(entry["teams"].items(), key=lambda item: (-item[1], item[0].casefold()))
        entry["teams"] = [name for name, _ in teams]
        entry["league_points"] = _number(entry["league_points"])
        entry["quiz_points"] = _number(entry["quiz_points"])
        nights_played = entry["quiz_nights"] or 1
        entry["average"] = round(float(entry["league_points"]) / nights_played, 2)
        standings.append(entry)

    def sort_key(entry):
        return (-float(entry["league_points"]), -float(entry["quiz_points"]), -entry["wins"], entry["quiz_nights"])

    standings.sort(key=lambda entry: sort_key(entry) + (entry["name"].casefold(),))
    previous_key = None
    previous_rank = 0
    for index, entry in enumerate(standings, start=1):
        key = sort_key(entry)
        if key != previous_key:
            previous_rank = index
            previous_key = key
        entry["rank"] = previous_rank
    return standings
