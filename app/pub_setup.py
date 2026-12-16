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

import hashlib
from dataclasses import dataclass, field
from datetime import date, datetime, time
from typing import Dict, Iterable, List, Optional, Sequence

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import admin_audit
from .invitations import ROLE_PUB_PUBLICAN, ROLE_QUIZMASTER
from .models import (
    Event,
    EventAttendee,
    EventChange,
    EventPlayer,
    EventResult,
    Invitation,
    League,
    LeagueQuizmaster,
    NightMailDelivery,
    Pub,
    PubPublican,
    QRCode,
    QRRedemption,
    Season,
    SheetCheckin,
    TableBooking,
    Team,
    TeamAchievement,
    TeamAlias,
    TeamJoinRequest,
    TeamMembership,
    User,
    VenueBrand,
)
from .pubs import pub_frozen
from .quiz_results import (
    MANUAL_SOURCE,
    STATUS_DRAFT,
    TRIAL_NIGHT_PREFIX,
    TRIAL_TEAMS_ACTION,
    is_trial_night,
    normalize_venue,
    record_change,
    trial_night_filter,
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

def local_today() -> date:
    """Today in the pubs' time zone (Europe/Berlin), like the season plan."""
    from .showcase import local_today as _local_today

    return _local_today()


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
    today = today or local_today()
    return (
        db.query(Season)
        .filter(Season.league_id == league.id, Season.end_date >= today)
        .order_by(Season.start_date, Season.id)
        .first()
    )


# --------------------------------------------------------------------------- #
# What publicans may create (admins: everything)
# --------------------------------------------------------------------------- #

def default_league_name(pub: Pub, max_length: int = 100) -> str:
    from .entitlements import LEAGUE_SUFFIX

    return pub.name[:max_length - len(LEAGUE_SUFFIX)] + LEAGUE_SUFFIX


def publican_may_create_league(db: Session, pub: Pub) -> bool:
    """A publican creates the house league only for a pub that never had one and is not frozen."""
    if pub_frozen(pub):
        return False
    return db.query(League.id).filter(League.pub_id == pub.id).first() is None


def can_create_league(db: Session, user: Optional[User], pub: Pub) -> bool:
    if user is None:
        return False
    return bool(user.is_admin) or publican_may_create_league(db, pub)


def can_create_season(db: Session, user: Optional[User], league: Optional[League],
                      today: Optional[date] = None) -> bool:
    """Publicans add a season only while the league has no running or upcoming one."""
    if user is None or league is None:
        return False
    return bool(user.is_admin) or running_or_next_season(db, league, today) is None


def venue_quizmasters(db: Session, league: League, venue: str) -> List[LeagueQuizmaster]:
    """Quizmaster grants for ``venue`` (or the whole league)."""
    return _venue_grants(db.query(LeagueQuizmaster).filter(LeagueQuizmaster.league_id == league.id).all(), venue)


def _venue_grants(grants: Iterable[LeagueQuizmaster], venue: str) -> List[LeagueQuizmaster]:
    key = normalize_venue(venue)
    return [grant for grant in grants
            if not (grant.venue or "").strip() or normalize_venue(grant.venue) == key]


def trial_external_id(league_id: int, venue: str) -> str:
    """Deterministic marker of a league's trial night at ``venue``.

    The unique ``(source, external_id)`` constraint then refuses a second trial
    night for the same pub (double click, two tabs).
    """
    digest = hashlib.sha256(normalize_venue(venue).encode("utf-8")).hexdigest()[:12]
    return f"{TRIAL_NIGHT_PREFIX}{league_id}:{digest}"


def _pick_trial(nights: Iterable[Event], venue: str) -> Optional[Event]:
    key = normalize_venue(venue)
    return next((night for night in nights if normalize_venue(night.location) == key), None)


def trial_night(db: Session, league: Optional[League], venue: str) -> Optional[Event]:
    if league is None:
        return None
    nights = (
        db.query(Event)
        .filter(Event.league_id == league.id, trial_night_filter())
        .order_by(Event.id.desc())
        .all()
    )
    exact = trial_external_id(league.id, venue)
    return next((night for night in nights if night.external_id == exact), None) or _pick_trial(nights, venue)


def _status(pub: Pub, league: Optional[League], *, publicans: List[str], invited_publicans: int,
            brand: Optional[VenueBrand], season: Optional[Season], quizmasters: int, invited: int,
            trial: Optional[Event]) -> SetupStatus:
    no_league = league is None
    steps = [
        SetupStep(STEP_PUB, done=True),
        SetupStep(STEP_PUBLICAN, done=bool(publicans) or invited_publicans > 0, optional=True),
        SetupStep(STEP_LEAGUE, done=not no_league),
        SetupStep(STEP_BRAND, done=bool(brand and brand.background_color and brand.accent_color), blocked=no_league),
        SetupStep(STEP_SEASON, done=season is not None, blocked=no_league),
        SetupStep(STEP_QUIZMASTERS, done=quizmasters > 0 or invited > 0, optional=True, blocked=no_league),
        # Printing leaves no trace; the poster is ready as soon as the league exists.
        SetupStep(STEP_POSTER, done=not no_league, optional=True, blocked=no_league),
        SetupStep(STEP_TRIAL, done=trial is not None, optional=True, blocked=no_league),
    ]
    return SetupStatus(pub=pub, league=league, steps=steps, season=season, trial=trial,
                       quizmaster_count=quizmasters, invited_count=invited, publican_names=publicans)


def setup_statuses(db: Session, pubs: Sequence[Pub], today: Optional[date] = None) -> List[SetupStatus]:
    """Progress of every wizard step for ``pubs``, derived from existing data only.

    A fixed number of queries however many pubs are listed (admin overview).
    """
    pubs = list(pubs)
    if not pubs:
        return []
    today = today or local_today()
    now = datetime.utcnow()
    pub_ids = [pub.id for pub in pubs]

    leagues: Dict[int, League] = {}
    for league in (db.query(League)
                   .filter(League.pub_id.in_(pub_ids), League.is_active == True,  # noqa: E712
                           League.pub_group_id.is_(None))
                   .order_by(League.id)):
        leagues.setdefault(league.pub_id, league)
    league_ids = [league.id for league in leagues.values()]

    publicans: Dict[int, List[str]] = {pub_id: [] for pub_id in pub_ids}
    for pub_id, username in (db.query(PubPublican.pub_id, User.username)
                             .join(User, User.id == PubPublican.user_id)
                             .filter(PubPublican.pub_id.in_(pub_ids))
                             .order_by(PubPublican.id)):
        publicans[pub_id].append(username)

    pending = (db.query(Invitation)
               .filter(Invitation.accepted_at.is_(None), Invitation.revoked_at.is_(None), Invitation.expires_at > now))
    invited_publicans: Dict[int, int] = {}
    for invitation in pending.filter(Invitation.role == ROLE_PUB_PUBLICAN, Invitation.pub_id.in_(pub_ids)):
        invited_publicans[invitation.pub_id] = invited_publicans.get(invitation.pub_id, 0) + 1

    by_league = {league_id: {"brands": [], "seasons": [], "grants": [], "invites": [], "trials": []}
                 for league_id in league_ids}
    if league_ids:
        for invitation in pending.filter(Invitation.role == ROLE_QUIZMASTER, Invitation.league_id.in_(league_ids)):
            by_league[invitation.league_id]["invites"].append(invitation)
        for brand in db.query(VenueBrand).filter(VenueBrand.league_id.in_(league_ids)):
            by_league[brand.league_id]["brands"].append(brand)
        for season in (db.query(Season).filter(Season.league_id.in_(league_ids), Season.end_date >= today)
                       .order_by(Season.start_date, Season.id)):
            by_league[season.league_id]["seasons"].append(season)
        for grant in db.query(LeagueQuizmaster).filter(LeagueQuizmaster.league_id.in_(league_ids)):
            by_league[grant.league_id]["grants"].append(grant)
        for night in (db.query(Event).filter(Event.league_id.in_(league_ids), trial_night_filter())
                      .order_by(Event.id.desc())):
            by_league[night.league_id]["trials"].append(night)

    statuses = []
    for pub in pubs:
        league = leagues.get(pub.id)
        venue, key = pub.name, normalize_venue(pub.name)
        if league is None:
            statuses.append(_status(pub, None, publicans=publicans[pub.id],
                                    invited_publicans=invited_publicans.get(pub.id, 0), brand=None, season=None,
                                    quizmasters=0, invited=0, trial=None))
            continue
        data = by_league[league.id]
        brand = next((row for row in data["brands"] if key and normalize_venue(row.venue) == key), None)
        exact = trial_external_id(league.id, venue)
        trial = (next((night for night in data["trials"] if night.external_id == exact), None)
                 or _pick_trial(data["trials"], venue))
        statuses.append(_status(
            pub, league, publicans=publicans[pub.id], invited_publicans=invited_publicans.get(pub.id, 0),
            brand=brand, season=data["seasons"][0] if data["seasons"] else None,
            quizmasters=len(_venue_grants(data["grants"], venue)),
            invited=sum(1 for row in data["invites"] if normalize_venue(row.venue) == key),
            trial=trial,
        ))
    return statuses


def setup_status(db: Session, pub: Pub, today: Optional[date] = None) -> SetupStatus:
    """Progress of every wizard step of one pub."""
    return setup_statuses(db, [pub], today)[0]


# --------------------------------------------------------------------------- #
# Trial night ("Probeabend")
# --------------------------------------------------------------------------- #

class TrialNightError(ValueError):
    """Raised when a trial night cannot be deleted (the code says why)."""


def create_trial_night(db: Session, league: League, venue: str, user: User, name: str) -> Event:
    """A draft night to try the results form with; never counts (caller commits).

    Returns the existing trial night of the pub if there is one. A concurrent
    second request hits the unique marker; that transaction is rolled back and
    the night of the first request is returned.
    """
    existing = trial_night(db, league, venue)
    if existing is not None:
        return existing
    external_id = trial_external_id(league.id, venue)
    event = Event(
        league_id=league.id,
        name=name[:100],
        location=" ".join(venue.split())[:200],
        # Today at the pub (Europe/Berlin), like every other night date.
        event_date=datetime.combine(local_today(), time(19, 0)),
        source=MANUAL_SOURCE,
        external_id=external_id,
        status=STATUS_DRAFT,
        quizmaster_id=user.id,
        quizmaster_name=" ".join(filter(None, [user.first_name, user.last_name])) or user.username,
    )
    db.add(event)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        existing = (db.query(Event)
                    .filter(Event.source == MANUAL_SOURCE, Event.external_id == external_id).first())
        if existing is None:
            raise
        return existing
    record_change(db, event, user, "draft", "trial night")
    admin_audit.audit(db, user, admin_audit.CREATE, event,
                      {"trial_night": [None, True], "league_id": [None, league.id], "venue": [None, event.location]})
    return event


SUMMARY_MAX = 255


def record_trial_teams(db: Session, event: Event, user: Optional[User], team_ids: Iterable[int]) -> None:
    """Remember teams a save of the trial night created, for the clean-up on deletion (caller commits)."""
    ids = sorted({int(team_id) for team_id in team_ids})
    chunk: List[str] = []
    for team_id in ids:
        candidate = chunk + [str(team_id)]
        if len(",".join(candidate)) > SUMMARY_MAX:
            record_change(db, event, user, TRIAL_TEAMS_ACTION, ",".join(chunk))
            candidate = [str(team_id)]
        chunk = candidate
    if chunk:
        record_change(db, event, user, TRIAL_TEAMS_ACTION, ",".join(chunk))


def trial_team_ids(db: Session, event: Event) -> set:
    """Ids of every team a save of this trial night created (also ones removed from it later)."""
    ids = set()
    for (summary,) in db.query(EventChange.summary).filter(EventChange.event_id == event.id,
                                                          EventChange.action == TRIAL_TEAMS_ACTION):
        ids.update(int(part) for part in (summary or "").split(",") if part.strip().isdigit())
    return ids


def team_referenced(db: Session, team_id: int, except_event_id: Optional[int] = None) -> bool:
    """True when anything but ``except_event_id``'s results and players points to the team.

    Covers every foreign key to ``teams`` plus a team owner (a claimed team).
    """
    if db.query(Team.id).filter(Team.id == team_id, Team.owner_id.isnot(None)).first() is not None:
        return True
    per_event = ((EventResult, EventResult.team_id, EventResult.event_id),
                 (EventPlayer, EventPlayer.team_id, EventPlayer.event_id))
    for model, column, event_column in per_event:
        query = db.query(model.id).filter(column == team_id)
        if except_event_id is not None:
            query = query.filter(event_column != except_event_id)
        if query.first() is not None:
            return True
    checks = (
        (TeamMembership, TeamMembership.team_id),
        (TeamJoinRequest, TeamJoinRequest.team_id),
        (QRRedemption, QRRedemption.team_id),
        (TeamAchievement, TeamAchievement.team_id),
        (TeamAlias, TeamAlias.team_id),
        (QRCode, QRCode.bound_team_id),
        (QRCode, QRCode.redeemed_at_team),
    )
    return any(db.query(model.id).filter(column == team_id).first() is not None for model, column in checks)


def _card_redeemed(db: Session, card: QRCode) -> bool:
    return bool(card.used or (card.use_count or 0) > 0 or card.bound_team_id or card.redeemed_at_team
                or card.redeemed_by
                or db.query(QRRedemption.id).filter(QRRedemption.qr_code_id == card.id).first() is not None
                or db.query(TeamAchievement.id).filter(TeamAchievement.qr_code_id == card.id).first() is not None)


def delete_trial_night(db: Session, event: Event, user: Optional[User] = None) -> List[int]:
    """Delete a trial night and the teams that only it created; returns the deleted team ids.

    Only drafts that carry the trial marker are deleted. A team goes only when
    a save of this trial created it and nothing else refers to it, so real
    teams of the league are never touched. Unredeemed QR codes of the trial go
    with it; a redeemed one keeps the night. Caller commits (and rolls back on
    an ``IntegrityError``).
    """
    if not is_trial_night(event) or event.status != STATUS_DRAFT:
        raise TrialNightError("not_trial")
    if db.query(EventAttendee.id).filter(EventAttendee.event_id == event.id).first() is not None \
            or db.query(TeamAchievement.id).filter(TeamAchievement.event_id == event.id).first() is not None:
        raise TrialNightError("in_use")
    cards = db.query(QRCode).filter(QRCode.event_id == event.id).all()
    if any(_card_redeemed(db, card) for card in cards):
        raise TrialNightError("in_use")
    created = trial_team_ids(db, event)
    candidates = sorted(team_id for team_id in created if not team_referenced(db, team_id, except_event_id=event.id))
    label = f"{event.name} @ {event.location}"
    event_id = event.id
    for card in cards:
        db.delete(card)
    for model in (EventChange, TableBooking, NightMailDelivery, SheetCheckin):
        db.query(model).filter(model.event_id == event.id).delete(synchronize_session=False)
    db.delete(event)  # results and players go with it (ORM cascade)
    db.flush()
    removed = []
    for team in db.query(Team).filter(Team.id.in_(candidates)).all() if candidates else []:
        if team_referenced(db, team.id):
            continue
        db.delete(team)
        removed.append(team.id)
    db.flush()
    admin_audit.audit(db, user, admin_audit.DELETE, model="events", target_id=event_id, label=label,
                      changes={"trial_night": [True, None], "deleted_team_ids": [sorted(removed), None],
                               "deleted_qr_codes": [len(cards), None]})
    return sorted(removed)
