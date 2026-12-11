"""Setup wizard for a new pub (#220): "Einrichtung in 10 Minuten".

Pub -> publican -> league with points scheme -> colours and logo -> season ->
quizmasters -> check-in poster -> trial night. There is no state table: the
progress of every step is derived from the data the step creates, so the
wizard can be left and resumed at any time and also notices work done on the
regular pages (admin pub page, venue page, season plan).

Who may use it:

* admins for every pub (and only admins create new pubs);
* publicans (``PubPublican``) for their own active pubs.
"""
from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import List, Optional

from sqlalchemy.orm import Session

from .invitations import ROLE_PUB_PUBLICAN, ROLE_QUIZMASTER, open_invitations
from .models import (
    Event,
    EventAttendee,
    EventChange,
    EventPlayer,
    EventResult,
    League,
    LeagueQuizmaster,
    NightMailDelivery,
    Pub,
    PubPublican,
    QRCode,
    QRRedemption,
    Season,
    TableBooking,
    Team,
    TeamAchievement,
    TeamAlias,
    TeamJoinRequest,
    TeamMembership,
    User,
)
from .night_report import venue_brand
from .quiz_results import (
    MANUAL_SOURCE,
    STATUS_DRAFT,
    TRIAL_NIGHT_PREFIX,
    is_trial_night,
    normalize_venue,
    record_change,
)

STEP_PUB = "pub"
STEP_PUBLICAN = "publican"
STEP_LEAGUE = "league"
STEP_BRAND = "brand"
STEP_SEASON = "season"
STEP_QUIZMASTERS = "quizmasters"
STEP_POSTER = "poster"
STEP_TRIAL = "trial"

# Steps that make a pub ready to play; the others are optional extras.
REQUIRED_STEPS = (STEP_PUB, STEP_LEAGUE, STEP_BRAND, STEP_SEASON)


@dataclass
class SetupStep:
    key: str
    done: bool
    optional: bool = False
    # A step that needs an earlier one first (e.g. colours need the league).
    blocked: bool = False


@dataclass
class SetupStatus:
    pub: Pub
    league: Optional[League]
    steps: List[SetupStep]
    season: Optional[Season] = None
    trial: Optional[Event] = None
    quizmaster_count: int = 0
    invited_count: int = 0
    publican_names: List[str] = field(default_factory=list)

    @property
    def required(self) -> List[SetupStep]:
        return [step for step in self.steps if not step.optional]

    @property
    def done_count(self) -> int:
        return sum(1 for step in self.required if step.done)

    @property
    def total(self) -> int:
        return len(self.required)

    @property
    def complete(self) -> bool:
        return self.done_count == self.total

    @property
    def next_step(self) -> Optional[str]:
        """First open required step, else the first open optional one."""
        for step in self.required:
            if not step.done and not step.blocked:
                return step.key
        for step in self.steps:
            if not step.done and not step.blocked:
                return step.key
        return None

    def step(self, key: str) -> Optional[SetupStep]:
        return next((step for step in self.steps if step.key == key), None)


# --------------------------------------------------------------------------- #
# Permissions
# --------------------------------------------------------------------------- #

def is_pub_publican_of(db: Session, user: Optional[User], pub: Optional[Pub]) -> bool:
    if user is None or pub is None or not pub.is_active:
        return False
    return db.query(PubPublican.id).filter(PubPublican.pub_id == pub.id,
                                           PubPublican.user_id == user.id).first() is not None


def can_setup_pub(db: Session, user: Optional[User], pub: Optional[Pub]) -> bool:
    """Admins for every pub, publicans for their own active pub only."""
    if user is None or pub is None or user.is_active is False:
        return False
    return bool(user.is_admin) or is_pub_publican_of(db, user, pub)


def setup_pubs(db: Session, user: Optional[User]) -> List[Pub]:
    """Pubs ``user`` may run the wizard for (admins: every pub)."""
    if user is None or user.is_active is False:
        return []
    if user.is_admin:
        return db.query(Pub).order_by(Pub.is_active.desc(), Pub.name).all()
    return (
        db.query(Pub)
        .join(PubPublican, PubPublican.pub_id == Pub.id)
        .filter(PubPublican.user_id == user.id, Pub.is_active == True)  # noqa: E712
        .order_by(Pub.name)
        .all()
    )


# --------------------------------------------------------------------------- #
# Status derivation
# --------------------------------------------------------------------------- #

def house_league(db: Session, pub: Pub) -> Optional[League]:
    """The pub's own league (oldest active one; group leagues stay out)."""
    return (
        db.query(League)
        .filter(League.pub_id == pub.id, League.is_active == True,  # noqa: E712
                League.pub_group_id.is_(None))
        .order_by(League.id)
        .first()
    )


def running_or_next_season(db: Session, league: League, today: Optional[date] = None) -> Optional[Season]:
    """A season that has not ended yet (running or upcoming)."""
    today = today or date.today()
    return (
        db.query(Season)
        .filter(Season.league_id == league.id, Season.end_date >= today)
        .order_by(Season.start_date, Season.id)
        .first()
    )


def venue_quizmasters(db: Session, league: League, venue: str) -> List[LeagueQuizmaster]:
    """Quizmaster grants for ``venue`` (or the whole league)."""
    key = normalize_venue(venue)
    return [
        grant for grant in db.query(LeagueQuizmaster).filter(LeagueQuizmaster.league_id == league.id).all()
        if not (grant.venue or "").strip() or normalize_venue(grant.venue) == key
    ]


def _pending(rows, now: datetime) -> int:
    return sum(1 for row in rows if row.expires_at > now)


def trial_night(db: Session, league: Optional[League], venue: str) -> Optional[Event]:
    if league is None:
        return None
    key = normalize_venue(venue)
    nights = (
        db.query(Event)
        .filter(Event.league_id == league.id, Event.external_id.startswith(TRIAL_NIGHT_PREFIX))
        .order_by(Event.id.desc())
        .all()
    )
    return next((night for night in nights if normalize_venue(night.location) == key), None)


def setup_status(db: Session, pub: Pub, today: Optional[date] = None) -> SetupStatus:
    """Progress of every wizard step, derived from existing data only."""
    now = datetime.utcnow()
    league = house_league(db, pub)
    venue = pub.name
    publicans = [link.user.username for link in pub.publicans if link.user is not None]
    invited_publicans = _pending(open_invitations(db, pub_id=pub.id, roles=(ROLE_PUB_PUBLICAN,)), now)
    brand = venue_brand(db, league.id, venue) if league is not None else None
    season = running_or_next_season(db, league, today) if league is not None else None
    quizmasters = venue_quizmasters(db, league, venue) if league is not None else []
    invited = (_pending(open_invitations(db, league_id=league.id, venue=venue, roles=(ROLE_QUIZMASTER,)), now)
               if league is not None else 0)
    trial = trial_night(db, league, venue)
    no_league = league is None
    steps = [
        SetupStep(STEP_PUB, done=True),
        SetupStep(STEP_PUBLICAN, done=bool(publicans) or invited_publicans > 0, optional=True),
        SetupStep(STEP_LEAGUE, done=not no_league),
        SetupStep(STEP_BRAND, done=bool(brand and brand.background_color and brand.accent_color), blocked=no_league),
        SetupStep(STEP_SEASON, done=season is not None, blocked=no_league),
        SetupStep(STEP_QUIZMASTERS, done=bool(quizmasters) or invited > 0, optional=True, blocked=no_league),
        # Printing leaves no trace; the poster is ready as soon as the league exists.
        SetupStep(STEP_POSTER, done=not no_league, optional=True, blocked=no_league),
        SetupStep(STEP_TRIAL, done=trial is not None, optional=True, blocked=no_league),
    ]
    return SetupStatus(pub=pub, league=league, steps=steps, season=season, trial=trial,
                       quizmaster_count=len(quizmasters), invited_count=invited, publican_names=publicans)


# --------------------------------------------------------------------------- #
# Trial night ("Probeabend")
# --------------------------------------------------------------------------- #

class TrialNightError(ValueError):
    """Raised when a trial night cannot be deleted (the code says why)."""


def create_trial_night(db: Session, league: League, venue: str, user: User, name: str) -> Event:
    """A draft night to try the results form with; never counts (caller commits)."""
    existing = trial_night(db, league, venue)
    if existing is not None:
        return existing
    now = datetime.utcnow()
    event = Event(
        league_id=league.id,
        name=name[:100],
        location=" ".join(venue.split())[:200],
        event_date=now.replace(hour=19, minute=0, second=0, microsecond=0),
        source=MANUAL_SOURCE,
        external_id=f"{TRIAL_NIGHT_PREFIX}{league.id}:{secrets.token_hex(8)}",
        status=STATUS_DRAFT,
        quizmaster_id=user.id,
        quizmaster_name=" ".join(filter(None, [user.first_name, user.last_name])) or user.username,
        # Set here (not by the database) so it compares with Team.created_at (UTC).
        created_at=now,
    )
    db.add(event)
    db.flush()
    record_change(db, event, user, "draft", "trial night")
    return event


def _team_in_use(db: Session, team_id: int) -> bool:
    checks = (
        (EventResult, EventResult.team_id),
        (EventPlayer, EventPlayer.team_id),
        (TeamMembership, TeamMembership.team_id),
        (TeamJoinRequest, TeamJoinRequest.team_id),
        (QRRedemption, QRRedemption.team_id),
        (TeamAchievement, TeamAchievement.team_id),
        (TeamAlias, TeamAlias.team_id),
        (QRCode, QRCode.bound_team_id),
    )
    return any(db.query(model.id).filter(column == team_id).first() is not None for model, column in checks)


def delete_trial_night(db: Session, event: Event) -> int:
    """Delete a trial night and the teams that only it created; returns how many teams went.

    Only drafts that carry the trial marker are deleted. Teams typed in the
    trial are removed when they were created after the trial and are used
    nowhere else, so real teams of the league are never touched.
    """
    if not is_trial_night(event) or event.status != STATUS_DRAFT:
        raise TrialNightError("not_trial")
    if db.query(EventAttendee.id).filter(EventAttendee.event_id == event.id).first() is not None \
            or db.query(QRCode.id).filter(QRCode.event_id == event.id).first() is not None \
            or db.query(TeamAchievement.id).filter(TeamAchievement.event_id == event.id).first() is not None:
        raise TrialNightError("in_use")
    team_ids = {result.team_id for result in event.results}
    created = event.created_at
    for model in (EventChange, TableBooking, NightMailDelivery):
        db.query(model).filter(model.event_id == event.id).delete(synchronize_session=False)
    db.delete(event)  # results and players go with it (ORM cascade)
    db.flush()
    removed = 0
    for team in db.query(Team).filter(Team.id.in_(team_ids)).all() if team_ids else []:
        if created is not None and team.created_at is not None and team.created_at < created:
            continue
        if _team_in_use(db, team.id):
            continue
        db.delete(team)
        removed += 1
    db.flush()
    return removed
