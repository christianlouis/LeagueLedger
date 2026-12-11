"""Badges (achievements) a team earns from its published quiz nights.

Computed on the fly from booked results, never stored: a corrected or deleted
result corrects the badges too, and new badges apply to old nights at once.
Each badge says how often and since when the team has it, so the team page
can show earned badges in colour and the open ones greyed out as a goal.
"""
from __future__ import annotations

from typing import Iterable, List

# key, Font Awesome icon, English name (msgid), English description (msgid).
# Order = order on the team page.
BADGES = (
    ("win", "fa-trophy", "Champions", "Won a quiz night."),
    ("runner_up", "fa-medal", "So close", "Finished second."),
    ("third", "fa-award", "On the podium", "Finished third."),
    ("clear_win", "fa-bolt", "Clear winner", "Won by two or more points."),
    ("back_to_back", "fa-fire", "Back to back", "Won two nights in a row."),
    ("tiebreak_win", "fa-crosshairs", "Nerves of steel", "Won a night that was tied on points."),
    ("every_round", "fa-graduation-cap", "Teacher's pet", "Best team in every round of a night."),
    ("estimate", "fa-bullseye", "Estimate ace", "Closest to the estimate question."),
    ("comeback", "fa-arrow-trend-up", "Comeback", "On the podium right after finishing in the bottom third."),
    ("nights_5", "fa-beer-mug-empty", "Familiar faces", "Played 5 quiz nights."),
    ("nights_10", "fa-chair", "Part of the furniture", "Played 10 quiz nights."),
    ("nights_25", "fa-landmark", "Old hands", "Played 25 quiz nights."),
    ("nights_50", "fa-crown", "Living legends", "Played 50 quiz nights."),
    ("red_lantern", "fa-lightbulb", "Red lantern", "Finished last. Someone has to."),
)

NIGHT_MILESTONES = ((5, "nights_5"), (10, "nights_10"), (25, "nights_25"), (50, "nights_50"))
CLEAR_WIN_MARGIN = 2


def _earned(found: dict, key: str, night: dict) -> None:
    entry = found.setdefault(key, {"count": 0, "first": night["date"], "last": night["date"]})
    entry["count"] += 1
    entry["first"] = min(entry["first"], night["date"])
    entry["last"] = max(entry["last"], night["date"])


def _round_leader_everywhere(night: dict, team_id: int) -> bool:
    field = night.get("field") or []
    if len(field) < 2:
        return False
    own = next((row for row in field if row["team_id"] == team_id), None)
    if own is None or len(own["rounds"]) < 2:
        return False
    for number, value in enumerate(own["rounds"]):
        if value is None:
            return False
        others = [row["rounds"][number] for row in field
                  if row["team_id"] != team_id and number < len(row["rounds"]) and row["rounds"][number] is not None]
        if not others or value < max(others):
            return False
    return True


def _estimate_ace(night: dict, team_id: int) -> bool:
    field = night.get("field") or []
    values = [(row["tiebreak"], row["team_id"]) for row in field if row.get("tiebreak") is not None]
    if len(values) < 2:
        return False
    best = min(value for value, _ in values)
    return any(value == best and owner == team_id for value, owner in values)


def team_badges(nights: List[dict], team_id: int, estimate_cards: Iterable[dict] = ()) -> List[dict]:
    """Every badge with ``earned``, ``count``, ``first`` for the team.

    ``nights`` as from ``team_stats.team_nights`` (newest first), each with
    ``field``: the rows of every team that night. ``estimate_cards``: nights
    (``event_id``, ``date``) the team won the estimate-question winner card
    (#261); they count for "Estimate ace" like the closest estimate on the
    score sheet, at most once per night.
    """
    found: dict = {}
    estimate_nights = set()
    ordered = sorted(nights, key=lambda night: (night["date"], night["event"].id))
    previous = None
    for count, night in enumerate(ordered, start=1):
        placement, teams = night["placement"], night["teams"]
        field = night.get("field") or []
        if placement == 1:
            _earned(found, "win", night)
            others = [row["quiz_points"] or 0 for row in field if row["team_id"] != team_id]
            own = night["quiz_points"] or 0
            if others and own - max(others) >= CLEAR_WIN_MARGIN:
                _earned(found, "clear_win", night)
            if others and max(others) == own:
                _earned(found, "tiebreak_win", night)
            if previous is not None and previous["placement"] == 1:
                _earned(found, "back_to_back", night)
        elif placement == 2 and teams >= 2:
            _earned(found, "runner_up", night)
        elif placement == 3 and teams >= 3:
            _earned(found, "third", night)
        if _round_leader_everywhere(night, team_id):
            _earned(found, "every_round", night)
        if _estimate_ace(night, team_id):
            _earned(found, "estimate", night)
            estimate_nights.add(night["event"].id)
        if (previous is not None and placement <= 3 and teams >= 4 and previous["teams"] >= 3
                and previous["placement"] > previous["teams"] * 2 / 3):
            _earned(found, "comeback", night)
        if teams >= 3 and placement == teams and placement > 1:
            _earned(found, "red_lantern", night)
        for milestone, key in NIGHT_MILESTONES:
            if count == milestone:
                _earned(found, key, night)
        previous = night
    for card in estimate_cards:
        if card["event_id"] not in estimate_nights:
            estimate_nights.add(card["event_id"])
            _earned(found, "estimate", card)

    badges = []
    for key, icon, name, description in BADGES:
        entry = found.get(key)
        badges.append({
            "key": key,
            "icon": icon,
            "name": name,
            "description": description,
            "earned": entry is not None,
            "count": entry["count"] if entry else 0,
            "first": entry["first"] if entry else None,
        })
    return badges
