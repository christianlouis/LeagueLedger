#!/usr/bin/env python3
from sqlalchemy import true as sa_true
from sqlalchemy import Column, Integer, String, ForeignKey, Boolean, Date, DateTime, Text, Float, UniqueConstraint, JSON, LargeBinary, Index
from sqlalchemy.orm import deferred, relationship
from sqlalchemy.sql import func
from sqlalchemy.ext.declarative import declarative_base
from datetime import datetime, timezone
from starlette.authentication import BaseUser

# This Base should be the single source of truth
Base = declarative_base()

class User(Base, BaseUser):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(50), unique=True, index=True, nullable=False)
    email = Column(String(100), unique=True, index=True, nullable=False)
    hashed_password = Column(String(255), nullable=True)  # Can be null for OAuth users
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())
    is_active = Column(Boolean, default=True)
    is_verified = Column(Boolean, default=False)
    is_admin = Column(Boolean, default=False)
    verification_token = Column(String(255), nullable=True)
    verification_token_expires_at = Column(DateTime, nullable=True)  # Added field for verification token expiration
    last_verification_email_sent = Column(DateTime, nullable=True)  # Track when verification email was last sent
    reset_token = Column(String(255), nullable=True)
    reset_token_expires_at = Column(DateTime, nullable=True)
    last_login = Column(DateTime, nullable=True)

    # OAuth fields
    is_oauth_user = Column(Boolean, default=False)
    oauth_id = Column(String(255), nullable=True)
    oauth_provider = Column(String(50), nullable=True)  # Primary OAuth provider
    
    # New field for multiple providers: store as JSON {provider_name: provider_user_id}
    additional_oauth_providers = Column(JSON, nullable=True)  
    
    # Profile fields
    first_name = Column(String(50), nullable=True)
    last_name = Column(String(50), nullable=True)
    picture = Column(String(255), nullable=True)  # URL to profile picture
    picture_manually_deleted = Column(Boolean, default=False)  # Track if user has deleted their profile picture
    
    # Privacy settings - JSON field to store privacy preferences
    # Default: { "email": "private", "teams": "public", "points": "public", "achievements": "public" }
    privacy_settings = Column(JSON, nullable=True)
    # Name shown in public tables instead of the username (issue #215).
    # Stored in the ``display_name`` column; the ``display_name`` property
    # below falls back to the username when it is empty.
    chosen_display_name = Column("display_name", String(40), nullable=True)
    # UI and mail language the user picked ("de"/"en"); NULL = follow the browser.
    # Last column on purpose: revision 0002 appends it to existing tables.
    language = Column(String(5), nullable=True)
    # Mail the morning after every quiz night the user played (#229). Off until
    # the user ticks it (GDPR: no mail without consent); ``_at`` records when.
    night_mail_opt_in = Column(Boolean, nullable=False, default=False, server_default="0")
    night_mail_opt_in_at = Column(DateTime, nullable=True)
    night_mail_opt_in_source = Column(String(20), nullable=True)  # "profile" | "offer"
    night_mail_opt_in_version = Column(String(20), nullable=True)  # consent wording version
    # White label (app/tenant.py): the player's home pub. The app shows itself in
    # this pub's look; set on the first visit of a pub's page, changeable in the profile.
    home_pub_id = Column(Integer, ForeignKey("pubs.id", name="fk_users_home_pub_id", ondelete="SET NULL"),
                         nullable=True)

    # Relationships
    memberships = relationship("TeamMembership", back_populates="user")
    points = relationship("UserPoints", back_populates="user")
    events_attended = relationship("EventAttendee", back_populates="user")
    owned_teams = relationship("Team", back_populates="owner")

    # BaseUser interface implementation
    @property
    def is_authenticated(self) -> bool:
        """Return True as this user is authenticated."""
        return True
        
    @property
    def display_name(self) -> str:
        """The user's chosen public name, or the username."""
        return self.chosen_display_name or self.username
        
    @property
    def identity(self) -> str:
        """Return the identity of this user."""
        return str(self.id)
        
    def get_default_privacy_settings(self):
        """Return the default privacy settings if none are set"""
        return {
            "email": "private",
            "full_name": "friends",
            "teams": "public",
            "points": "public", 
            "achievements": "public",
            "events": "friends"
        }
        
    def get_privacy_settings(self):
        """Get user's privacy settings or default if not set"""
        if not self.privacy_settings:
            return self.get_default_privacy_settings()
        return self.privacy_settings

    def __repr__(self):
        return f"<User {self.username}>"


# Add SystemSettings model for storing setup configuration
class SystemSettings(Base):
    __tablename__ = "system_settings"
    id = Column(Integer, primary_key=True, autoincrement=True)
    setup_completed = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    def __repr__(self):
        return f"<SystemSettings setup_completed={self.setup_completed}>"


class OAuthAccount(Base):
    __tablename__ = "oauth_accounts"
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"))
    provider = Column(String(50))  # e.g., "google", "facebook"
    provider_user_id = Column(String(255))
    access_token = Column(String(255))
    expires_at = Column(DateTime, nullable=True)
    refresh_token = Column(String(255), nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    
    user = relationship("User")


class League(Base):
    __tablename__ = "leagues"
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), unique=True, nullable=False)
    slug = Column(String(120), unique=True, nullable=False, index=True)
    description = Column(Text, nullable=True)
    publisher_name = Column(String(100), nullable=True)
    is_active = Column(Boolean, default=True)
    # League scoring (issue #187): league points per placement of a quiz night,
    # e.g. [10, 8, 6, 5, 4, 3, 2, 1]. The last entry is awarded to every lower
    # placement (participation). NULL = DEFAULT_PLACEMENT_POINTS.
    placement_points = Column(JSON, nullable=True)
    # Off by default: QR-code points are shown but never change the ranking.
    # On: they become the tiebreaker right after the total quiz points.
    qr_points_tiebreaker = Column(Boolean, default=False, nullable=False, server_default="0")
    # Number of rounds on the score sheet; the results form then asks for
    # points per round. NULL/0 = only a total per team.
    result_rounds = Column(Integer, nullable=True)
    # Multi-pub: the pub that runs this league (its "house league"); its
    # publicans get publican rights for the pub's nights in this league.
    pub_id = Column(Integer, ForeignKey("pubs.id", ondelete="SET NULL"), nullable=True, index=True)
    # Group league of a pub network (only used when PUB_GROUPS_ENABLED is on).
    pub_group_id = Column(Integer, ForeignKey("pub_groups.id", ondelete="SET NULL"), nullable=True, index=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())
    # Named ranks teams climb with their all-time league points, e.g.
    # [{"min": 0, "name": "Rookies"}, {"min": 50, "name": "Regulars"}]; NULL = default ranks.
    rank_tiers = Column(JSON, nullable=True)
    # Guest list: teams with fewer nights than this and no win are listed below
    # the table as guests, without a rank. NULL = off (everyone is ranked).
    guest_min_nights = Column(Integer, nullable=True)

    pub = relationship("Pub", back_populates="leagues", foreign_keys=[pub_id])
    pub_group = relationship("PubGroup", back_populates="leagues", foreign_keys=[pub_group_id])
    teams = relationship("Team", back_populates="league")
    qr_sets = relationship("QRSet", back_populates="league")
    qr_codes = relationship("QRCode", back_populates="league")
    events = relationship("Event", back_populates="league")
    seasons = relationship("Season", back_populates="league", order_by="Season.start_date.desc()",
                           cascade="all, delete-orphan")

    def __repr__(self):
        return f"<League {self.name}>"


class Season(Base):
    """A league season, e.g. "Rover League 2027" from 1 January to 31 December.

    Standings can be shown for the whole season or up to ``halfway_date``
    (the "halfway standings" announced mid-season). Both dates are inclusive.
    """
    __tablename__ = "seasons"
    id = Column(Integer, primary_key=True, index=True)
    league_id = Column(Integer, ForeignKey("leagues.id"), nullable=False, index=True)
    name = Column(String(100), nullable=False)
    start_date = Column(Date, nullable=False)
    end_date = Column(Date, nullable=False)
    halfway_date = Column(Date, nullable=True)
    created_at = Column(DateTime, server_default=func.now())

    league = relationship("League", back_populates="seasons")

    __table_args__ = (UniqueConstraint('league_id', 'name', name='_league_season_name_uc'),)

    def __repr__(self):
        return f"<Season {self.name} {self.start_date}..{self.end_date}>"


class Team(Base):
    __tablename__ = "teams"
    id = Column(Integer, primary_key=True, index=True)
    league_id = Column(Integer, ForeignKey("leagues.id"), nullable=True, index=True)
    name = Column(String(100), nullable=False)
    description = Column(Text, nullable=True)
    logo_url = Column(String(255), nullable=True)  # Add logo URL field
    is_public = Column(Boolean, default=False)  # For team privacy setting
    is_open = Column(Boolean, default=False)  # Whether anyone can join without approval
    is_active = Column(Boolean, default=True)  # Add this column to fix the error
    created_at = Column(DateTime, default=datetime.utcnow)  # For team founded date
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    owner_id = Column(Integer, ForeignKey("users.id"), nullable=True)

    # Relationships
    league = relationship("League", back_populates="teams")
    members = relationship("TeamMembership", back_populates="team", cascade="all, delete-orphan")
    owner = relationship("User", back_populates="owned_teams")

    __table_args__ = (UniqueConstraint('league_id', 'name', name='_league_team_name_uc'),)


class TeamAlias(Base):
    """Another spelling of a team's name in a league ("Quizzly Bärs").

    Written when two teams are merged: the merged team's name points to the
    team that stays, so typing the old spelling again books the right team.
    ``name_key`` is the normalised spelling (see ``app.team_merge.name_key``).
    """
    __tablename__ = "team_aliases"
    id = Column(Integer, primary_key=True, index=True)
    league_id = Column(Integer, ForeignKey("leagues.id"), nullable=False, index=True)
    team_id = Column(Integer, ForeignKey("teams.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(100), nullable=False)
    name_key = Column(String(100), nullable=False)
    created_at = Column(DateTime, server_default=func.now())

    team = relationship("Team")

    __table_args__ = (UniqueConstraint('league_id', 'name_key', name='_league_alias_key_uc'),)


class TeamJoinRequest(Base):
    __tablename__ = "team_join_requests"
    id = Column(Integer, primary_key=True, index=True)
    team_id = Column(Integer, ForeignKey("teams.id"), nullable=False)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    message = Column(String(500), nullable=True)  # Specified length for VARCHAR
    status = Column(String(20), default="pending")  # pending, approved, denied
    request_token = Column(String(100), unique=True, nullable=False, index=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    # Relationships
    team = relationship("Team")
    user = relationship("User")

    __table_args__ = (UniqueConstraint('team_id', 'user_id', 'status', name='_team_user_request_status_uc'),)


class TeamMembership(Base):
    __tablename__ = "team_membership"
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    team_id = Column(Integer, ForeignKey("teams.id"), nullable=False)
    is_admin = Column(Boolean, default=False)
    is_captain = Column(Boolean, default=False)  # Added captain status
    joined_at = Column(DateTime, server_default=func.now())

    user = relationship("User", back_populates="memberships")
    team = relationship("Team", back_populates="members")

    __table_args__ = (UniqueConstraint('user_id', 'team_id', name='_user_team_uc'),)


class QRSet(Base):
    """A set of related QR codes, such as codes for different placements in a quiz"""
    __tablename__ = "qr_sets"
    id = Column(Integer, primary_key=True, index=True)
    league_id = Column(Integer, ForeignKey("leagues.id"), nullable=True, index=True)
    name = Column(String(100), nullable=False)
    description = Column(Text, nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)

    # Relationships
    league = relationship("League", back_populates="qr_sets")
    qr_codes = relationship("QRCode", back_populates="qr_set")
    creator = relationship("User")


class QRCode(Base):
    """Unified QR code model that includes all the functionality of the old QRTicket and QRCode models"""
    __tablename__ = "qr_codes"
    id = Column(Integer, primary_key=True, index=True)
    league_id = Column(Integer, ForeignKey("leagues.id"), nullable=True, index=True)
    code = Column(String(128), unique=True, index=True, nullable=False)  # Unique token
    points = Column(Float, default=0, nullable=False)
    title = Column(String(100), nullable=True)  # e.g., "1st Place", "2nd Place"
    description = Column(String(255), nullable=True)
    
    # Set relationship
    league = relationship("League", back_populates="qr_codes")
    qr_set_id = Column(Integer, ForeignKey("qr_sets.id"), nullable=True)
    qr_set = relationship("QRSet", back_populates="qr_codes")
    
    # Achievement relationship
    achievement_name = Column(String(255), nullable=True)  # Name of achievement this QR code grants
    is_achievement_only = Column(Boolean, default=False)  # True for QR codes that grant achievements but no points
    
    # Redemption info
    redeemed_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    redeemed_at_team = Column(Integer, ForeignKey("teams.id"), nullable=True)
    redeemed_at = Column(DateTime, nullable=True)
    used = Column(Boolean, default=False)
    
    # Extended functionality
    max_uses = Column(Integer, nullable=True)  # null = single use, >1 for multi-use codes
    # Number of redemptions so far; guarded by a conditional UPDATE (see app/redemptions.py)
    use_count = Column(Integer, nullable=False, default=0, server_default="0")
    created_at = Column(DateTime, server_default=func.now())
    expires_at = Column(DateTime, nullable=True)  # null = never expires
    
    # Event tracking
    # Explicit index (0010): MySQL needs one of its own for the foreign key
    # next to the unique (event_id, prize) below.
    event_id = Column(Integer, ForeignKey("events.id"), nullable=True, index=True)
    event = relationship("Event")

    # Winner cards (#261): one code per prize of a quiz night ("first",
    # "second", "third", "estimate"), printed several times. The first scan
    # binds the code to a team; every later scan joins that team.
    prize = Column(String(20), nullable=True)
    bound_team_id = Column(Integer, ForeignKey("teams.id", name="fk_qr_codes_bound_team_id", ondelete="SET NULL"),
                           nullable=True)
    bound_team = relationship("Team", foreign_keys=[bound_team_id])
    # True when the card was bound to a team that already had members: later
    # scans then send a join request to the captain instead of joining directly.
    join_by_request = Column(Boolean, nullable=True, default=False)

    __table_args__ = (UniqueConstraint("event_id", "prize", name="uq_qr_codes_event_prize"),)

    def __repr__(self):
        if self.title:
            return f"QR Code: {self.title} ({self.points} points)"
        return f"QR Code: {self.points} points"


class QRRedemption(Base):
    """One redemption of a QR code: who, when, for which team, how many points.

    This is the source of truth for QR points (leaderboard, team pages) and the
    audit record for #163. ``QRCode.redeemed_by`` / ``redeemed_at_team`` only
    keep the *latest* redemption for backwards compatibility.

    A code can be redeemed at most once per team and once per user; multi-use
    codes additionally stop at ``QRCode.max_uses``.
    """
    __tablename__ = "qr_redemptions"
    __table_args__ = (
        UniqueConstraint("qr_code_id", "team_id", name="uq_qr_redemption_code_team"),
        UniqueConstraint("qr_code_id", "user_id", name="uq_qr_redemption_code_user"),
    )
    id = Column(Integer, primary_key=True, index=True)
    # Nullable so the audit row survives when an admin deletes the code, team or user.
    qr_code_id = Column(Integer, ForeignKey("qr_codes.id"), nullable=True, index=True)
    code = Column(String(128), nullable=False)  # snapshot of the code string
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    team_id = Column(Integer, ForeignKey("teams.id"), nullable=True, index=True)
    league_id = Column(Integer, ForeignKey("leagues.id"), nullable=True, index=True)
    points = Column(Float, nullable=False, default=0)
    redeemed_at = Column(DateTime, nullable=False, default=datetime.now, index=True)
    source = Column(String(20), nullable=False, default="qr")  # qr | backfill
    client_ip = Column(String(64), nullable=True)

    qr_code = relationship("QRCode")
    user = relationship("User")
    team = relationship("Team")

    def __repr__(self):
        return f"<QRRedemption code={self.code} team={self.team_id} points={self.points}>"


class TeamAchievement(Base):
    __tablename__ = "team_achievements"
    id = Column(Integer, primary_key=True, index=True)
    team_id = Column(Integer, ForeignKey("teams.id"))
    name = Column(String(255), nullable=False)  # e.g., "1st Place"
    event_id = Column(Integer, ForeignKey("events.id"), nullable=True)
    description = Column(Text, nullable=True)
    achieved_at = Column(DateTime, server_default=func.now())
    qr_code_id = Column(Integer, ForeignKey("qr_codes.id"), nullable=True)
    
    # Relationships
    team = relationship("Team")
    event = relationship("Event")
    qr_code = relationship("QRCode")


class Event(Base):
    __tablename__ = "events"
    id = Column(Integer, primary_key=True, index=True)
    league_id = Column(Integer, ForeignKey("leagues.id"), nullable=True, index=True)
    name = Column(String(100), nullable=False)
    description = Column(Text, nullable=True)
    location = Column(String(200), nullable=True)
    event_date = Column(DateTime, nullable=False)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    # Quiz result booking (issue #187). ``location`` doubles as the venue name.
    # ``source`` is "manual" for results typed in by a quizmaster, or the name
    # of the sending system (e.g. "quizarium") for webhook deliveries.
    source = Column(String(30), nullable=True)
    external_id = Column(String(128), nullable=True)
    payload_hash = Column(String(64), nullable=True)
    quizmaster_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    quizmaster_name = Column(String(100), nullable=True)
    # "draft" results are only visible to the quizmaster; tables, the public
    # API and the embed count "published" nights only. Webhook deliveries and
    # nights from before this column existed are published.
    status = Column(String(20), nullable=False, default="published", server_default="published")
    # Number/name of the question set played this night, e.g. "117" or "Xmas 3".
    # The same set can run on several nights; teams see which sets they know.
    quiz_set = Column(String(40), nullable=True)

    # Relationships
    league = relationship("League", back_populates="events")
    attendees = relationship("EventAttendee", back_populates="event")
    quizmaster = relationship("User", foreign_keys=[quizmaster_id])
    results = relationship(
        "EventResult",
        back_populates="event",
        cascade="all, delete-orphan",
        order_by="EventResult.rank",
    )
    players = relationship(
        "EventPlayer",
        back_populates="event",
        cascade="all, delete-orphan",
        order_by="EventPlayer.name",
    )

    __table_args__ = (UniqueConstraint('source', 'external_id', name='_event_source_external_uc'),)


class EventResult(Base):
    """Points and rank a team scored at one quiz night (manual or webhook)."""
    __tablename__ = "event_results"
    id = Column(Integer, primary_key=True, index=True)
    event_id = Column(Integer, ForeignKey("events.id", ondelete="CASCADE"), nullable=False, index=True)
    team_id = Column(Integer, ForeignKey("teams.id"), nullable=False, index=True)
    rank = Column(Integer, nullable=True)
    points = Column(Float, nullable=False, default=0)
    score = Column(Float, nullable=True)  # raw quiz score, informational only
    # Points per round as typed from the score sheet, e.g. [7, 5, 6, 4, 8, 6];
    # ``points`` is their sum. NULL when only a total was entered.
    round_scores = Column(JSON, nullable=True)
    # Deviation in the estimate question; the smaller one wins a tie on points.
    tiebreak = Column(Float, nullable=True)
    source = Column(String(30), nullable=False, default="manual")  # "manual" or webhook sender, e.g. "quizarium"
    entered_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    # Answer-sheet codes the team played on this night, e.g. "HTZ" or "HTZ MGX"
    # (a replacement set). Players who scanned the team card of such a code
    # are booked for this team (quizarium answer sheets, team card).
    sheet_codes = Column(String(40), nullable=True)

    event = relationship("Event", back_populates="results")
    team = relationship("Team")

    __table_args__ = (UniqueConstraint('event_id', 'team_id', name='_event_team_result_uc'),)


class EventPlayer(Base):
    """One player at one quiz night, playing for one team.

    This is what makes the individual player table work even when people
    switch teams from week to week: a player is tied to a team per night, not
    for good. Players are either registered users (QR check-in or QR claim)
    or plain names typed in by the quizmaster / sent by the webhook.
    ``name_key`` is the normalised name used to recognise the same player on
    other nights; a user-linked row also matches by ``user_id``.
    """
    __tablename__ = "event_players"
    id = Column(Integer, primary_key=True, index=True)
    event_id = Column(Integer, ForeignKey("events.id", ondelete="CASCADE"), nullable=False, index=True)
    team_id = Column(Integer, ForeignKey("teams.id"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    name = Column(String(100), nullable=False)
    name_key = Column(String(100), nullable=False, index=True)
    source = Column(String(30), nullable=False, default="manual")  # manual | checkin | qr | webhook sender
    created_at = Column(DateTime, server_default=func.now())

    event = relationship("Event", back_populates="players")
    team = relationship("Team")
    user = relationship("User")

    __table_args__ = (UniqueConstraint('event_id', 'name_key', name='_event_player_name_uc'),)


class SheetCheckin(Base):
    """A player who scanned the team card of an answer-sheet code at a quiz night.

    The printed answer sheets give every team a short code ("PZX"); the team
    card handed out with them carries a QR code for that code and night.
    Players check in by name (an account is optional). The code only means
    something for this one night: once the quizmaster books the team's result
    with its sheet code(s), these players are booked for that team.
    """
    __tablename__ = "sheet_checkins"
    id = Column(Integer, primary_key=True, index=True)
    event_id = Column(Integer, ForeignKey("events.id", ondelete="CASCADE"), nullable=False, index=True)
    sheet_code = Column(String(8), nullable=False)
    name = Column(String(100), nullable=False)
    name_key = Column(String(100), nullable=False)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    # Team name as typed by the player (a hint for the quizmaster, never booked as is).
    team_name = Column(String(100), nullable=True)
    created_at = Column(DateTime, server_default=func.now())

    event = relationship("Event")
    user = relationship("User")

    __table_args__ = (UniqueConstraint('event_id', 'name_key', name='_sheet_checkin_name_uc'),)


class LeagueQuizmaster(Base):
    """Grants a user the quizmaster role for a league, optionally for one venue only."""
    __tablename__ = "league_quizmasters"
    id = Column(Integer, primary_key=True, index=True)
    league_id = Column(Integer, ForeignKey("leagues.id"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    venue = Column(String(200), nullable=True)  # NULL = every venue of the league
    # Extra rights a publican can hand out ("Unterrechte"):
    # correct every night at the venue, not only one's own ...
    can_edit_all_nights = Column(Boolean, nullable=False, default=False, server_default="0")
    # ... and merge duplicate teams of the league.
    can_merge_teams = Column(Boolean, nullable=False, default=False, server_default="0")
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, server_default=func.now())

    league = relationship("League")
    user = relationship("User", foreign_keys=[user_id])

    __table_args__ = (UniqueConstraint('league_id', 'user_id', 'venue', name='_league_quizmaster_venue_uc'),)


class VenuePublican(Base):
    """The owner of a venue (pub) in a league, e.g. Ralf and Neil at the Irish Rover.

    A publican sees and corrects every quiz night at the venue, enters results
    like a quizmaster, adds and removes the venue's quizmasters, hands out
    their extra rights and merges duplicate teams. ``venue`` is the venue name
    as used in ``Event.location``.
    """
    __tablename__ = "venue_publicans"
    id = Column(Integer, primary_key=True, index=True)
    league_id = Column(Integer, ForeignKey("leagues.id"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    venue = Column(String(200), nullable=False)
    created_at = Column(DateTime, server_default=func.now())

    league = relationship("League")
    user = relationship("User")

    __table_args__ = (UniqueConstraint('league_id', 'user_id', 'venue', name='_venue_publican_uc'),)


class Pub(Base):
    """A pub (venue) on the platform, created by an admin (multi-pub operation).

    ``name`` is the venue name used for quiz nights (``Event.location``,
    matched case-insensitively), e.g. "Irish Rover". ``slug`` is ready for the
    planned per-pub subdomains (epic #193).
    """
    __tablename__ = "pubs"
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(200), unique=True, nullable=False)
    slug = Column(String(120), unique=True, nullable=False, index=True)
    city = Column(String(100), nullable=True)
    website = Column(String(255), nullable=True)
    is_active = Column(Boolean, nullable=False, default=True, server_default="1")
    created_at = Column(DateTime, server_default=func.now())

    # Public showcase page /pubs/<slug> (or the pub's own domain): the shop
    # window of the pub's quiz. Edited by the pub's publicans and admins.
    tagline = Column(String(200), nullable=True)
    description = Column(Text, nullable=True)
    address = Column(String(255), nullable=True)
    instagram_url = Column(String(255), nullable=True)
    facebook_url = Column(String(255), nullable=True)
    # Up to MAX_FEED_POSTS links to single Instagram/Facebook posts, embedded
    # with the networks' token-free post embeds (loaded only after a click).
    feed_posts = Column(JSON, nullable=True)
    # Facebook page plugin (timeline of the page), also click-to-load.
    show_facebook_page = Column(Boolean, nullable=False, default=False, server_default="0")
    hashtags = Column(String(200), nullable=True)
    # Own domain, e.g. "quiz.irish-rover.de" (CNAME to LeagueLedger, set by an admin).
    custom_domain = Column(String(253), unique=True, nullable=True)
    # Set by an admin once DNS + certificate work; only then do links use the domain.
    custom_domain_verified = Column(Boolean, nullable=False, default=False, server_default="0")
    # Instagram profile embed (header + latest posts, token-free), also click-to-load.
    show_instagram_profile = Column(Boolean, nullable=False, default=False, server_default="0")

    # Table booking on the showcase: "none" (first come, first served),
    # "reserve" (free reservation of a whole table) or "tickets" (a whole table
    # is bought in advance; KaufDeinQuiz collects and pays the pub's share out).
    booking_mode = Column(String(20), nullable=False, default="none", server_default="none")
    # Ticket price per table in cents, gross (tickets mode).
    table_price_cents = Column(Integer, nullable=True)
    # Revenue share: percent of the ticket price that is paid out to the pub (set by an admin).
    pub_share_percent = Column(Integer, nullable=True)
    booking_note = Column(String(500), nullable=True)
    # Optional picture of the room with the tables marked, shown above the table choice
    # (orientation only). JPEG/PNG, at most 1600 px; deferred so pub lists stay light.
    seat_plan_image = deferred(Column(LargeBinary(length=16 * 1024 * 1024), nullable=True))
    seat_plan_image_type = Column(String(20), nullable=True)
    seat_plan_image_updated = Column(DateTime, nullable=True)

    # Plan (LeagueLedger#221): "house" (the Irish Rover), "subscription"
    # (KaufDeinQuiz Pub-Abo, set by the signed entitlement from the shop),
    # "trial", or NULL for pubs an admin created by hand. plan_status "frozen"
    # keeps league, showcase and history readable but blocks new quiz nights.
    plan = Column(String(20), nullable=True)
    plan_status = Column(String(20), nullable=False, default="active", server_default="active")
    # Opaque reference of the shop subscription ("kdq-<24 hex>"); unique per pub.
    subscription_ref = Column(String(64), unique=True, index=True, nullable=True)
    entitlement_issued_at = Column(DateTime, nullable=True)
    entitlement_event_id = Column(String(120), nullable=True)
    # Lead language of the pub's quiz ("de" or "en"; quizarium#184): English is the
    # master content language, the Irish Rover plays in English. Pub pages render in
    # it unless the visitor chose a language (app.i18n.get_locale_from_request).
    lead_language = Column(String(5), nullable=False, default="de", server_default="de")
    # White label (app/tenant.py): the whole app appears in the pub's look. Name
    # shown instead of "LeagueLedger" (installed app, title, header), three colour
    # picks (corrected to WCAG AA) and a font set (tenant.FONT_SETS).
    app_name = Column(String(40), nullable=True)
    theme_primary = Column(String(7), nullable=True)
    theme_accent = Column(String(7), nullable=True)
    theme_paper = Column(String(7), nullable=True)
    theme_font = Column(String(20), nullable=True)
    # Demo pub (sales showcase, scripts/seed_demo_pubs.py): hidden from public lists and search engines.
    is_demo = Column(Boolean, nullable=False, default=False, server_default="0")
    # QR features (scan tab, QR claim codes, check-in poster, winner cards) for this pub's
    # bubble; off = results only by the quizmaster. Default on.
    qr_enabled = Column(Boolean, nullable=False, default=True, server_default=sa_true())

    leagues = relationship("League", back_populates="pub", foreign_keys="League.pub_id")
    publicans = relationship("PubPublican", back_populates="pub", cascade="all, delete-orphan")
    tables = relationship("PubTable", back_populates="pub", cascade="all, delete-orphan",
                          order_by="PubTable.position")
    group_links = relationship("PubGroupMember", back_populates="pub", cascade="all, delete-orphan")
    news = relationship("PubNews", back_populates="pub", cascade="all, delete-orphan",
                        order_by="PubNews.starts_on.desc(), PubNews.id.desc()")

    def __repr__(self):
        return f"<Pub {self.name}>"


class PubNews(Base):
    """A short news item on the pub's showcase ("Quiz starts at 7 pm from January")."""
    __tablename__ = "pub_news"
    id = Column(Integer, primary_key=True, index=True)
    pub_id = Column(Integer, ForeignKey("pubs.id", ondelete="CASCADE"), nullable=False, index=True)
    title = Column(String(120), nullable=False)
    body = Column(Text, nullable=True)
    # Shown from starts_on until ends_on (inclusive; open-ended when empty).
    starts_on = Column(Date, nullable=False)
    ends_on = Column(Date, nullable=True)
    created_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, server_default=func.now())

    pub = relationship("Pub", back_populates="news")


class PubTable(Base):
    """A table of a pub that can be reserved or bought as a whole (seat plan)."""
    __tablename__ = "pub_tables"
    id = Column(Integer, primary_key=True, index=True)
    pub_id = Column(Integer, ForeignKey("pubs.id", ondelete="CASCADE"), nullable=False, index=True)
    label = Column(String(40), nullable=False)
    seats = Column(Integer, nullable=False)
    position = Column(Integer, nullable=False, default=0, server_default="0")
    is_active = Column(Boolean, nullable=False, default=True, server_default="1")

    pub = relationship("Pub", back_populates="tables")


class TableBooking(Base):
    """A whole table booked for one quiz night (reservation or bought ticket).

    ``slot`` is "<event_id>:<table_id>" while the booking holds the table and
    NULL once it is cancelled or expired; its unique key makes a double booking
    impossible even when two people click at the same moment. Contact data is
    removed some weeks after the night (``bookings.purge_contacts``); amounts
    stay for the payout to the pub.
    """
    __tablename__ = "table_bookings"
    id = Column(Integer, primary_key=True, index=True)
    event_id = Column(Integer, ForeignKey("events.id", ondelete="CASCADE"), nullable=False, index=True)
    pub_table_id = Column(Integer, ForeignKey("pub_tables.id", ondelete="CASCADE"), nullable=False, index=True)
    slot = Column(String(40), nullable=True, unique=True)
    status = Column(String(20), nullable=False)  # reserved | pending | paid | cancelled | expired
    team_name = Column(String(100), nullable=False)
    contact_name = Column(String(100), nullable=True)
    email = Column(String(100), nullable=True)
    persons = Column(Integer, nullable=False)
    amount_cents = Column(Integer, nullable=False, default=0, server_default="0")
    pub_share_cents = Column(Integer, nullable=False, default=0, server_default="0")
    token_hash = Column(String(64), nullable=False, unique=True)
    stripe_session_id = Column(String(255), nullable=True, unique=True)
    hold_until = Column(DateTime, nullable=True)  # pending: table held while paying
    created_at = Column(DateTime, nullable=False, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    paid_at = Column(DateTime, nullable=True)
    cancelled_at = Column(DateTime, nullable=True)
    paid_out_at = Column(DateTime, nullable=True)  # pub share paid out (admin)
    language = Column(String(5), nullable=True)  # language of the guest's mails

    event = relationship("Event")
    table = relationship("PubTable")


class PubPublican(Base):
    """A publican (Wirt) of a pub: publican rights for the pub's nights in all of its leagues."""
    __tablename__ = "pub_publicans"
    id = Column(Integer, primary_key=True, index=True)
    pub_id = Column(Integer, ForeignKey("pubs.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, server_default=func.now())

    pub = relationship("Pub", back_populates="publicans")
    user = relationship("User", foreign_keys=[user_id])

    __table_args__ = (UniqueConstraint('pub_id', 'user_id', name='_pub_publican_uc'),)


class PubGroup(Base):
    """A network of pubs with a joint group league (feature flag PUB_GROUPS_ENABLED).

    The group table combines the league points the member pubs' teams earn in
    their own leagues. ``exchange_points`` lets the group table merge teams that
    play under the same name at several member pubs.
    """
    __tablename__ = "pub_groups"
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), unique=True, nullable=False)
    slug = Column(String(120), unique=True, nullable=False, index=True)
    description = Column(Text, nullable=True)
    is_active = Column(Boolean, nullable=False, default=False, server_default="0")
    exchange_points = Column(Boolean, nullable=False, default=False, server_default="0")
    created_at = Column(DateTime, server_default=func.now())

    members = relationship("PubGroupMember", back_populates="group", cascade="all, delete-orphan")
    leagues = relationship("League", back_populates="pub_group", foreign_keys="League.pub_group_id")


class PubGroupMember(Base):
    __tablename__ = "pub_group_members"
    id = Column(Integer, primary_key=True, index=True)
    group_id = Column(Integer, ForeignKey("pub_groups.id", ondelete="CASCADE"), nullable=False, index=True)
    pub_id = Column(Integer, ForeignKey("pubs.id", ondelete="CASCADE"), nullable=False, index=True)

    group = relationship("PubGroup", back_populates="members")
    pub = relationship("Pub", back_populates="group_links")

    __table_args__ = (UniqueConstraint('group_id', 'pub_id', name='_pub_group_member_uc'),)


class VenueBrand(Base):
    """How a venue's share images look: colours and logo (e.g. the Irish Rover).

    One row per league and venue (``venue`` as in ``Event.location``). The logo
    is stored in the database as a downscaled PNG, so it survives redeploys
    without a volume. Publicans and admins edit it on /quizmaster/venue.
    """
    __tablename__ = "venue_brands"
    id = Column(Integer, primary_key=True, index=True)
    league_id = Column(Integer, ForeignKey("leagues.id", ondelete="CASCADE"), nullable=False, index=True)
    venue = Column(String(200), nullable=False)
    background_color = Column(String(7), nullable=True)  # "#123c30"
    accent_color = Column(String(7), nullable=True)      # "#f5c067"
    # MEDIUMBLOB on MySQL; the upload is shrunk to at most 600 px before saving.
    # Deferred: looking up a venue's brand must not load every venue's logo.
    logo_png = deferred(Column(LargeBinary(length=16 * 1024 * 1024), nullable=True))
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (UniqueConstraint('league_id', 'venue', name='_venue_brand_uc'),)


class EventChange(Base):
    """Who changed the results of a quiz night, and when (several people enter results)."""
    __tablename__ = "event_changes"
    id = Column(Integer, primary_key=True, index=True)
    event_id = Column(Integer, ForeignKey("events.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    action = Column(String(20), nullable=False)  # created | updated | published | unpublished
    summary = Column(String(255), nullable=True)
    # Local time like event dates and QR redemptions, so the log reads like the quiz night.
    created_at = Column(DateTime, nullable=False, default=datetime.now)

    user = relationship("User")


class LeagueChange(Base):
    """Who changed a league's scoring rules, and when (#222).

    League points are recalculated from the placements on every request, so a
    new placement table or tie rule also changes past tables; this log keeps
    the old and new value of every such change.
    """
    __tablename__ = "league_changes"
    id = Column(Integer, primary_key=True, index=True)
    league_id = Column(Integer, ForeignKey("leagues.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    field = Column(String(50), nullable=False)  # placement_points | qr_points_tiebreaker
    old_value = Column(String(500), nullable=True)
    new_value = Column(String(500), nullable=True)
    # Published nights in the current season when the change was saved.
    affected_nights = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, nullable=False, default=datetime.now)

    user = relationship("User")


class NightMailDelivery(Base):
    """One night mail per (user, quiz night) (#229): the row is claimed before sending,
    so a restarted or parallel job never mails the same night twice."""
    __tablename__ = "night_mail_deliveries"
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    event_id = Column(Integer, ForeignKey("events.id", ondelete="CASCADE"), nullable=False, index=True)
    status = Column(String(20), nullable=False, default="sending")  # sending | sent | failed
    attempts = Column(Integer, nullable=False, default=1, server_default="1")
    created_at = Column(DateTime, nullable=False, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    sent_at = Column(DateTime, nullable=True)

    __table_args__ = (UniqueConstraint("user_id", "event_id", name="uq_night_mail_user_event"),)


class PubWebhook(Base):
    """An outbound webhook receiver of a pub (#231), e.g. Zapier or the pub's website.

    LeagueLedger POSTs a signed JSON message to ``url`` whenever a night at the
    pub is published, corrected or taken back. ``secret`` signs every delivery
    (HMAC-SHA256, see docs/integrations/outbound-webhooks.md); the publican
    copies it into the receiving system.
    """
    __tablename__ = "pub_webhooks"
    id = Column(Integer, primary_key=True, index=True)
    pub_id = Column(Integer, ForeignKey("pubs.id", ondelete="CASCADE"), nullable=False, index=True)
    url = Column(String(500), nullable=False)
    secret = Column(String(80), nullable=False)
    is_active = Column(Boolean, nullable=False, default=True, server_default="1")
    created_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, nullable=False, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    last_success_at = Column(DateTime, nullable=True)
    last_failure_at = Column(DateTime, nullable=True)
    last_error = Column(String(200), nullable=True)

    pub = relationship("Pub")
    deliveries = relationship("WebhookDelivery", back_populates="webhook", cascade="all, delete-orphan",
                              passive_deletes=True)


class WebhookDelivery(Base):
    """One message to one pub webhook (outbox, #231).

    The body is stored as sent, so retries and the signature use the exact
    same bytes. A sender claims a row by moving ``next_attempt_at`` forward
    (lease); a crashed sender's row is picked up again when the lease ends.
    """
    __tablename__ = "webhook_deliveries"
    id = Column(Integer, primary_key=True, index=True)
    uuid = Column(String(36), nullable=False, unique=True)
    webhook_id = Column(Integer, ForeignKey("pub_webhooks.id", ondelete="CASCADE"), nullable=False, index=True)
    event_id = Column(Integer, ForeignKey("events.id", ondelete="SET NULL"), nullable=True, index=True)
    event_type = Column(String(40), nullable=False)
    body = Column(Text, nullable=False)
    status = Column(String(12), nullable=False, default="pending", index=True)  # pending | sent | failed
    attempts = Column(Integer, nullable=False, default=0, server_default="0")
    next_attempt_at = Column(DateTime, nullable=False, index=True)
    created_at = Column(DateTime, nullable=False, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
                        index=True)
    delivered_at = Column(DateTime, nullable=True)
    last_status_code = Column(Integer, nullable=True)
    last_error = Column(String(200), nullable=True)

    webhook = relationship("PubWebhook", back_populates="deliveries")


class EventAttendee(Base):
    __tablename__ = "event_attendees"
    id = Column(Integer, primary_key=True, index=True)
    event_id = Column(Integer, ForeignKey("events.id"), nullable=False)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    check_in_time = Column(DateTime, server_default=func.now())
    
    # Relationships
    event = relationship("Event", back_populates="attendees")
    user = relationship("User", back_populates="events_attended")


class UserPoints(Base):
    __tablename__ = "user_points"
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    points = Column(Float, nullable=False, default=0)
    reason = Column(String(200), nullable=True)
    awarded_at = Column(DateTime, server_default=func.now())
    
    # Relationships
    user = relationship("User", back_populates="points")


class Invitation(Base):
    """An invitation to a role: quizmaster, venue publican or pub publican (#214).

    Either by e-mail (``email`` set) or as a shareable link without an address
    (``email`` NULL, ``label`` names who it is meant for), e.g. for WhatsApp.

    The link carries a random token; only its SHA-256 hash is stored. An
    invitation is valid for 14 days, once: ``accepted_at`` is set by a
    conditional UPDATE, so two clicks at the same moment cannot both redeem it.
    Scope: ``league_id`` (+ optional ``venue``) for quizmasters and venue
    publicans, ``pub_id`` for pub publicans.
    """
    __tablename__ = "invitations"
    id = Column(Integer, primary_key=True, index=True)
    email = Column(String(100), nullable=True, index=True)  # NULL = link invitation
    role = Column(String(20), nullable=False)  # quizmaster | venue_publican | pub_publican
    league_id = Column(Integer, ForeignKey("leagues.id", ondelete="CASCADE"), nullable=True, index=True)
    venue = Column(String(200), nullable=True)  # NULL = every venue of the league (quizmaster only)
    pub_id = Column(Integer, ForeignKey("pubs.id", ondelete="CASCADE"), nullable=True, index=True)
    can_edit_all_nights = Column(Boolean, nullable=False, default=False, server_default="0")
    can_merge_teams = Column(Boolean, nullable=False, default=False, server_default="0")
    token_hash = Column(String(64), nullable=False, unique=True)
    language = Column(String(5), nullable=True)
    invited_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    created_at = Column(DateTime, nullable=False, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    last_sent_at = Column(DateTime, nullable=False, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    send_count = Column(Integer, nullable=False, default=1, server_default="1")
    expires_at = Column(DateTime, nullable=False)
    accepted_at = Column(DateTime, nullable=True)
    accepted_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    revoked_at = Column(DateTime, nullable=True)
    revoked_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    label = Column(String(100), nullable=True)  # link invitations: who it is meant for (last: added by 0004)

    league = relationship("League")
    pub = relationship("Pub")
    inviter = relationship("User", foreign_keys=[invited_by])

    def __repr__(self):
        return f"<Invitation {self.role} {self.email or self.label}>"


class InvitationSend(Base):
    """One invitation mail sent (first send or resend), for the per-inviter daily cap (#214)."""
    __tablename__ = "invitation_sends"
    id = Column(Integer, primary_key=True, index=True)
    invitation_id = Column(Integer, ForeignKey("invitations.id", ondelete="CASCADE"), nullable=True, index=True)
    inviter_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    sent_at = Column(DateTime, nullable=False, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))

    invitation = relationship("Invitation")

    __table_args__ = (Index("ix_invitation_sends_inviter_sent", "inviter_id", "sent_at"),)


class AdminAudit(Base):
    """Who did which administrative action, when, to what (#64).

    Written by ``app.admin_audit.audit`` in the same transaction as the action.
    ``user_id`` goes NULL when the account is deleted; ``username`` keeps the
    name it had at the time. ``changes`` is a compact JSON diff with secrets
    (passwords, tokens, hashes, keys, QR/invite codes) redacted. Entries older
    than 365 days are pruned by ``python -m app.admin_audit prune``.
    """
    __tablename__ = "admin_audit"
    id = Column(Integer, primary_key=True)
    created_at = Column(DateTime, nullable=False, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
                        index=True)  # UTC
    user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    username = Column(String(100), nullable=True)
    action = Column(String(30), nullable=False, index=True)
    target_model = Column(String(50), nullable=False, index=True)
    target_id = Column(Integer, nullable=True)
    target_label = Column(String(200), nullable=True)
    changes = Column(JSON, nullable=True)


def _utcnow_naive():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class WalletPass(Base):
    """A team pass in Apple or Google Wallet that one player added (#180).

    Created only when the player clicks "Add to Wallet" on their team's page
    (opt-in). ``serial`` is random and is the only id that leaves the server;
    the pass carries team data only (name, league, place, points, next night)
    and a QR code with the public team page URL, never personal data.
    ``content_hash`` is the hash of the content last sent out: the refresh
    loop compares it to decide whether devices need a push / Google a PATCH.
    Revoked passes (removed by the player, left the team, account deleted)
    are voided on the devices and deleted a few days later.
    """
    __tablename__ = "wallet_passes"
    id = Column(Integer, primary_key=True)
    serial = Column(String(40), unique=True, nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    team_id = Column(Integer, ForeignKey("teams.id", ondelete="CASCADE"), nullable=False, index=True)
    created_at = Column(DateTime, nullable=False, default=_utcnow_naive)
    updated_at = Column(DateTime, nullable=False, default=_utcnow_naive, index=True)  # UTC, last content change
    content_hash = Column(String(64), nullable=True)
    apple = Column(Boolean, nullable=False, default=False, server_default="0")  # a .pkpass was downloaded
    google = Column(Boolean, nullable=False, default=False, server_default="0")  # a Google save link was made
    revoked_at = Column(DateTime, nullable=True)
    # Key of the news line last announced to Google (one Google message per news item)
    news_key = Column(String(64), nullable=True)

    user = relationship("User")
    team = relationship("Team")
    devices = relationship("WalletDevice", back_populates="wallet_pass", cascade="all, delete-orphan")

    __table_args__ = (UniqueConstraint('user_id', 'team_id', name='_wallet_user_team_uc'),)


class WalletDevice(Base):
    """An Apple device that registered a pass for update pushes (PassKit web service)."""
    __tablename__ = "wallet_devices"
    id = Column(Integer, primary_key=True)
    pass_id = Column(Integer, ForeignKey("wallet_passes.id", ondelete="CASCADE"), nullable=False, index=True)
    device_id = Column(String(128), nullable=False, index=True)
    push_token = Column(String(255), nullable=False)
    created_at = Column(DateTime, nullable=False, default=_utcnow_naive)

    wallet_pass = relationship("WalletPass", back_populates="devices")

    __table_args__ = (UniqueConstraint('device_id', 'pass_id', name='_wallet_device_pass_uc'),)


class TeamNightSignup(Base):
    """A team says "we will probably come" to a planned quiz night.

    Not a reservation: nothing is held or promised. The pub and the quizmaster
    see who is likely to come, the team gets a reminder on its wallet pass,
    and short-notice news for the night (e.g. a cancellation) reaches it.
    ``user_id`` is the member who signed up (NULL once that account is gone).
    """
    __tablename__ = "team_night_signups"
    id = Column(Integer, primary_key=True)
    team_id = Column(Integer, ForeignKey("teams.id", ondelete="CASCADE"), nullable=False, index=True)
    event_id = Column(Integer, ForeignKey("events.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, nullable=False, default=_utcnow_naive)

    team = relationship("Team")
    event = relationship("Event")

    __table_args__ = (UniqueConstraint('team_id', 'event_id', name='_team_night_signup_uc'),)


class WalletNews(Base):
    """A short message shown on wallet passes, with a lock-screen notification.

    ``kind``: ``team`` (a captain to the team's passes), ``night`` (quizmaster
    or pub to the teams of one quiz night; ``signed_only`` limits it to teams
    that signed up) or ``cancelled`` (written when a night with sign-ups is
    cancelled; its text is rendered in each player's language). News shows
    for ``NEWS_HOURS`` after ``created_at`` (UTC).
    """
    __tablename__ = "wallet_news"
    id = Column(Integer, primary_key=True)
    kind = Column(String(20), nullable=False)
    team_id = Column(Integer, ForeignKey("teams.id", ondelete="CASCADE"), nullable=True, index=True)
    event_id = Column(Integer, ForeignKey("events.id", ondelete="CASCADE"), nullable=True, index=True)
    league_id = Column(Integer, ForeignKey("leagues.id", ondelete="CASCADE"), nullable=True, index=True)
    signed_only = Column(Boolean, nullable=False, default=True, server_default="1")
    text = Column(String(140), nullable=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, nullable=False, default=_utcnow_naive, index=True)


class ApiKey(Base):
    """A key for the public API v1 (#177), bound to exactly one league.

    The full key (``ll_<prefix>_<secret>``) is shown once; only its SHA-256
    hash is stored. A key acts with the rights its creator has in the league
    *right now* (admin, quizmaster or publican): a revoked role or a
    deactivated account makes the key useless without touching it.
    """
    __tablename__ = "api_keys"
    id = Column(Integer, primary_key=True)
    league_id = Column(Integer, ForeignKey("leagues.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(80), nullable=False)
    prefix = Column(String(16), nullable=False, unique=True)
    key_hash = Column(String(64), nullable=False)
    scopes = Column(JSON, nullable=False)
    created_at = Column(DateTime, nullable=False, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))  # UTC
    last_used_at = Column(DateTime, nullable=True)  # UTC, updated at most every few minutes
    expires_at = Column(DateTime, nullable=True)  # UTC; NULL = no expiry
    revoked_at = Column(DateTime, nullable=True)  # UTC

    league = relationship("League")
    user = relationship("User")
# --------------------------------------------------------------------------- #
# MCP server OAuth (#178, #281): LeagueLedger is the authorization server for
# its own MCP endpoint. Only hashes of codes and tokens are stored.
# --------------------------------------------------------------------------- #

class McpOAuthClient(Base):
    """An MCP client registered via Dynamic Client Registration (RFC 7591).

    ``client_metadata`` is the registered metadata without the secret: the
    secret is derived from SECRET_KEY and the client id (app/mcp_server/oauth.py),
    so nothing secret is stored here.
    """
    __tablename__ = "mcp_oauth_clients"
    id = Column(Integer, primary_key=True)
    client_id = Column(String(64), nullable=False, unique=True, index=True)
    client_name = Column(String(200), nullable=True)
    client_metadata = Column(JSON, nullable=False)
    created_at = Column(DateTime, nullable=False, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))  # UTC
    last_used_at = Column(DateTime, nullable=True)  # UTC, set when a user approves it


class McpOAuthCode(Base):
    """A short-lived authorization code (PKCE), usable once."""
    __tablename__ = "mcp_oauth_codes"
    id = Column(Integer, primary_key=True)
    code_hash = Column(String(64), nullable=False, unique=True)
    client_id = Column(String(64), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    redirect_uri = Column(Text, nullable=False)
    redirect_uri_explicit = Column(Boolean, nullable=False, default=True)
    code_challenge = Column(String(128), nullable=False)
    scopes = Column(String(100), nullable=False)
    resource = Column(String(500), nullable=True)
    expires_at = Column(DateTime, nullable=False)  # UTC
    used_at = Column(DateTime, nullable=True)  # UTC


class McpOAuthGrant(Base):
    """One connection of an MCP client to a user's account.

    Holds the current access and refresh token (as SHA-256 hashes). Refreshing
    rotates both in place; deleting the row disconnects the client.
    """
    __tablename__ = "mcp_oauth_grants"
    id = Column(Integer, primary_key=True)
    client_id = Column(String(64), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    scopes = Column(String(100), nullable=False)
    resource = Column(String(500), nullable=True)
    access_hash = Column(String(64), nullable=False, unique=True)
    access_expires_at = Column(DateTime, nullable=False)  # UTC
    refresh_hash = Column(String(64), nullable=False, unique=True)
    refresh_expires_at = Column(DateTime, nullable=False)  # UTC
    created_at = Column(DateTime, nullable=False, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))  # UTC
    last_used_at = Column(DateTime, nullable=True)  # UTC


class PushSubscription(Base):
    """A browser/device that agreed to Web Push notifications (#279).

    ``endpoint`` is the push service URL of that browser (FCM, Mozilla, Apple);
    ``p256dh``/``auth`` are the browser's public keys for the encrypted payload.
    Removed when the user switches push off, deletes the account, or the push
    service answers 404/410 (the browser dropped the subscription).
    """
    __tablename__ = "push_subscriptions"
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    endpoint = Column(Text, nullable=False)
    # sha256 of the endpoint: a unique index on the full URL is too long for MySQL.
    endpoint_hash = Column(String(64), nullable=False, unique=True)
    p256dh = Column(String(200), nullable=False)
    auth = Column(String(100), nullable=False)
    user_agent = Column(String(200), nullable=True)
    created_at = Column(DateTime, nullable=False, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))  # UTC
    last_success_at = Column(DateTime, nullable=True)  # UTC
    failures = Column(Integer, nullable=False, default=0, server_default="0")


class PushDelivery(Base):
    """One "results are out" push per (user, quiz night) (#279), claimed before sending."""
    __tablename__ = "push_deliveries"
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    event_id = Column(Integer, ForeignKey("events.id", ondelete="CASCADE"), nullable=False, index=True)
    created_at = Column(DateTime, nullable=False, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))  # UTC

    __table_args__ = (UniqueConstraint("user_id", "event_id", name="uq_push_delivery_user_event"),)


class MobileDevice(Base):
    """A phone running the native LeagueLedger app that agreed to push (mobile/).

    ``token`` is the Expo push token (``ExponentPushToken[...]``); Expo's push
    service forwards to APNs/FCM, so the server needs no Apple/Google push keys.
    Removed when the user switches push off, signs out on that phone, deletes the
    account, or Expo answers ``DeviceNotRegistered``.
    """
    __tablename__ = "mobile_devices"
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    token = Column(String(200), nullable=False, unique=True)
    platform = Column(String(10), nullable=True)  # ios / android
    app_version = Column(String(20), nullable=True)
    created_at = Column(DateTime, nullable=False, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))  # UTC
    last_success_at = Column(DateTime, nullable=True)  # UTC
    failures = Column(Integer, nullable=False, default=0, server_default="0")


class MobileLoginCode(Base):
    """One-time hand-over from the system browser login to the app's web view.

    Google and Apple refuse sign-ins inside an embedded web view, so the app
    signs in in the system browser, gets this code back through its URL scheme
    and trades it (plus the PKCE verifier only the app knows) for a session in
    its web view. Valid for two minutes, used once; only hashes are stored.
    """
    __tablename__ = "mobile_login_codes"
    id = Column(Integer, primary_key=True, index=True)
    code_hash = Column(String(64), nullable=False, unique=True)
    challenge = Column(String(64), nullable=False)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    expires_at = Column(DateTime, nullable=False)  # UTC
    used_at = Column(DateTime, nullable=True)  # UTC
