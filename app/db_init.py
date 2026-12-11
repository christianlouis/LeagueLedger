#!/usr/bin/env python3
"""
Database initialisation: schema, migrations, first-admin bootstrap and the
optional demo seed.

A fresh install never gets default credentials. The first admin comes from
ADMIN_EMAIL (+ ADMIN_PASSWORD, or a generated password logged once). Demo data
is only seeded with LEAGUELEDGER_SEED_DEMO=true outside production.
"""
import logging
import os
import random
import secrets
import uuid
from datetime import datetime, timedelta
from sqlalchemy import func, inspect
from sqlalchemy.orm import Session
from passlib.context import CryptContext
import asyncio

from .models import User, League, Team, TeamMembership, QRCode, QRSet, TeamAchievement, Event, SystemSettings
from .db import SessionLocal, engine
from .security_config import is_production

logger = logging.getLogger(__name__)

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

def get_password_hash(password: str) -> str:
    return pwd_context.hash(password)

def table_has_column(engine, table_name, column_name):
    """Check if a table has a specific column."""
    inspector = inspect(engine)
    if table_name not in inspector.get_table_names():
        return False
    columns = [col['name'] for col in inspector.get_columns(table_name)]
    return column_name in columns

def ensure_schema(bind=None) -> None:
    """Schema check at app startup (#218).

    Schema changes are Alembic's job: ``python -m app.migrate`` runs before
    uvicorn (see Dockerfile). When Alembic already manages the database, startup
    runs no DDL at all - not even when the database is behind, so two processes
    never migrate at the same time. Only a database that Alembic does not manage
    yet (someone started uvicorn without the migrate step, e.g. an old compose
    file) is migrated here, through the same locked code path.
    """
    from . import migrate

    bind = bind or engine
    managed, at_head = migrate.is_managed_and_current(bind)
    if managed:
        if not at_head:
            logger.error(
                "Database schema is not at the latest Alembic revision. "
                "Run `python -m app.migrate` before starting the app."
            )
        return
    logger.warning("Database is not managed by Alembic yet; migrating now. Run `python -m app.migrate` before the app instead.")
    migrate.migrate(bind)


async def init_db():
    """Initialize the database: schema check, then data seeding."""
    await asyncio.to_thread(ensure_schema)
    await asyncio.to_thread(seed_startup_data)


# Startup seeding waits at most this long for the lock (migrations wait 10
# minutes): uvicorn's startup, and with it the startup probe, must not hang.
SEED_LOCK_TIMEOUT_SECONDS = 30


def seed_startup_data(bind=None, lock_timeout: float = SEED_LOCK_TIMEOUT_SECONDS) -> None:
    """Startup data steps, serialised across replicas by the migration lock.

    Several replicas start at the same time (#183); without the lock two of
    them could both find no system settings row or no admin and create one.
    If another process holds the lock longer than ``lock_timeout`` (it is
    seeding or migrating itself), this process skips the steps: they are
    idempotent and the holder or the next start does them.
    """
    from . import migrate

    try:
        with migrate.migration_lock(bind or engine, timeout=lock_timeout):
            _seed_startup_steps()
    except migrate.LockTimeout:
        logger.warning(
            "Startup data steps skipped: another process held the database lock for more than %ss",
            lock_timeout,
        )


def _seed_startup_steps() -> None:
    # Demo data only on explicit request (never in production)
    if demo_seed_enabled():
        seed_db()
    # Audit rows for QR codes redeemed before qr_redemptions existed
    backfill_qr_redemptions()
    # Old releases seeded demo accounts with published passwords; disable them
    disable_known_demo_passwords()
    # Initialize system settings if needed
    init_system_settings()
    # Make sure there is exactly the admin the operator configured
    bootstrap_admin()
    # Let that admin sign in through the operator's own IdP (ADMIN_OAUTH_PROVIDER)
    prepare_admin_oauth()


# Accounts and passwords that releases up to v0.1.1 seeded automatically in every
# install. The passwords are public (they are in the git history), so an install
# that still has them is open to anyone. Only these usernames are checked, which
# keeps startup fast however many users exist.
KNOWN_DEMO_CREDENTIALS = {
    "admin": ("password",),
    "john_quizmaster": ("password123",),
    "sarah_johnson": ("password123",),
    "mike_peters": ("password123",),
    "emma_wilson": ("password123",),
    "robert_brown": ("password123",),
}


def disable_known_demo_passwords(db: Session = None) -> list:
    """Remove the password of any account that still uses a published demo password.

    The account itself, its teams and points stay. It can sign in again through
    Authentik or a password reset. Returns the affected usernames.
    """
    own_session = db is None
    db = db or SessionLocal()
    affected = []
    try:
        users = db.query(User).filter(User.username.in_(list(KNOWN_DEMO_CREDENTIALS))).all()
        for user in users:
            if not user.hashed_password:
                continue
            for known in KNOWN_DEMO_CREDENTIALS[user.username]:
                try:
                    matches = pwd_context.verify(known, user.hashed_password)
                except (ValueError, TypeError):
                    matches = False
                if matches:
                    user.hashed_password = None
                    affected.append(user.username)
                    break
        if affected:
            db.commit()
            logger.warning(
                "Disabled the published demo password of %d account(s): %s. "
                "They can sign in via Authentik or a password reset.",
                len(affected), ", ".join(affected),
            )
    except Exception:
        db.rollback()
        logger.exception("Checking for published demo passwords failed")
    finally:
        if own_session:
            db.close()
    return affected


def backfill_qr_redemptions():
    from .redemptions import backfill_redemptions
    db = SessionLocal()
    try:
        backfill_redemptions(db)
    except Exception:
        db.rollback()
        logger.exception("Backfilling QR redemptions failed")
    finally:
        db.close()


def _env_flag(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in ("1", "true", "yes", "on")


def demo_seed_enabled() -> bool:
    """Demo users/teams (with well-known passwords) are opt-in and dev-only."""
    if not _env_flag("LEAGUELEDGER_SEED_DEMO"):
        return False
    if is_production():
        logger.error(
            "LEAGUELEDGER_SEED_DEMO is set but LEAGUELEDGER_ENV is production; "
            "refusing to seed demo accounts with known passwords."
        )
        return False
    return True


def get_configured_admin_email():
    email = os.getenv("ADMIN_EMAIL", "").strip()
    return email or None


def prepare_admin_oauth(db: Session = None):
    """Reserve the ADMIN_EMAIL account for the operator's own login provider.

    Admin accounts are never linked to a newly seen OAuth identity by e-mail
    (see ``app.auth.linking``). An operator who wants to log in through their
    own IdP sets ``ADMIN_OAUTH_PROVIDER`` (e.g. ``authentik``). This marks the
    admin account with that provider but no subject yet, so the first login
    via that provider binds its subject - and only if the provider vouches for
    the e-mail (``email_verified`` or ``OAUTH_TRUSTED_EMAIL_PROVIDERS``).
    Accounts already bound to a provider are left alone. Returns the user that
    was marked, else None.
    """
    provider = os.getenv("ADMIN_OAUTH_PROVIDER", "").strip().lower()
    email = get_configured_admin_email()
    if not provider or not email:
        return None
    own_session = db is None
    if own_session:
        db = SessionLocal()
    try:
        user = db.query(User).filter(func.lower(User.email) == email.lower(), User.is_admin == True).first()  # noqa: E712
        if user is None or user.oauth_provider:
            return None
        user.oauth_provider = provider
        user.oauth_id = None
        db.commit()
        logger.info("Admin %s may now sign in via %s (ADMIN_OAUTH_PROVIDER).", user.username, provider)
        return user
    finally:
        if own_session:
            db.close()


def bootstrap_admin(db: Session = None):
    """Create or promote the first admin from ADMIN_EMAIL. Fails closed.

    * An admin already exists -> nothing happens.
    * ADMIN_EMAIL unset       -> no admin is created; a warning is logged.
    * A user with that email exists (e.g. after a first OIDC login) -> promoted.
    * Otherwise a local account is created. The password is ADMIN_PASSWORD or,
      if unset, a random one that is logged exactly once. To sign in with the
      same email via Authentik/OIDC instead, set ADMIN_OAUTH_PROVIDER (see
      ``prepare_admin_oauth``); admin accounts are never linked by e-mail alone.

    Returns the admin user that was created/promoted, else None.
    """
    own_session = db is None
    if own_session:
        db = SessionLocal()
    try:
        if db.query(User).filter(User.is_admin == True).first():  # noqa: E712
            return None

        email = get_configured_admin_email()
        if not email:
            logger.warning(
                "No admin account exists and ADMIN_EMAIL is not set. Set ADMIN_EMAIL "
                "(and optionally ADMIN_PASSWORD) and restart to create the first admin."
            )
            return None

        user = db.query(User).filter(func.lower(User.email) == email.lower()).first()
        generated_password = None
        if user:
            user.is_admin = True
            logger.info("Promoted existing user %s to admin (ADMIN_EMAIL).", user.username)
        else:
            password = os.getenv("ADMIN_PASSWORD", "")
            if not password:
                password = generated_password = secrets.token_urlsafe(18)
            elif len(password) < 12:
                logger.error("ADMIN_PASSWORD must be at least 12 characters; admin not created.")
                return None
            base_username = os.getenv("ADMIN_USERNAME", "").strip() or email.split("@", 1)[0][:40] or "admin"
            username = base_username
            counter = 1
            while db.query(User).filter(func.lower(User.username) == username.lower()).first():
                username = f"{base_username}{counter}"
                counter += 1
            user = User(
                username=username,
                email=email,
                hashed_password=get_password_hash(password),
                is_admin=True,
                is_active=True,
                is_verified=True,
            )
            db.add(user)

        settings = db.query(SystemSettings).first()
        if not settings:
            settings = SystemSettings(setup_completed=True)
            db.add(settings)
        else:
            settings.setup_completed = True
        db.commit()
        db.refresh(user)

        if generated_password:
            # Printed once on first start; it is not stored anywhere in clear text.
            logger.warning(
                "Created initial admin '%s' <%s> with generated password: %s  "
                "(shown only once - change it after first login)",
                user.username, email, generated_password,
            )
        else:
            logger.info("Initial admin '%s' <%s> is ready.", user.username, email)
        return user
    except Exception:
        db.rollback()
        logger.exception("Admin bootstrap failed")
        return None
    finally:
        if own_session:
            db.close()

def init_system_settings():
    """Initialize the system settings table if it doesn't exist."""
    db = SessionLocal()
    try:
        # Check if there's already a system settings record
        settings = db.query(SystemSettings).first()
        if not settings:
            # Create initial system settings with setup_completed = False
            settings = SystemSettings(setup_completed=False)
            db.add(settings)
            db.commit()
            print("System settings initialized.")
    except Exception as e:
        print(f"Error initializing system settings: {e}")
    finally:
        db.close()

def seed_db():
    """Seed the database with DEMO data (known passwords!). Dev-only, opt-in."""
    db = SessionLocal()
    
    try:
        # Only seed if tables are empty
        if db.query(User).count() > 0:
            print("Database already has data. Skipping seeding.")
            return
        
        # Create users with properly hashed passwords
        users = [
            User(
                username="admin",
                email="admin@example.com",
                hashed_password=get_password_hash("password"),
                is_admin=True,  # Set admin privileges
                privacy_settings={
                    "email": "private",
                    "full_name": "friends",
                    "teams": "public",
                    "points": "public", 
                    "achievements": "public",
                    "events": "friends"
                }
            ),
            User(
                username="john_quizmaster",
                email="john@example.com",
                hashed_password=get_password_hash("password123"),
                privacy_settings={
                    "email": "friends",
                    "full_name": "public",
                    "teams": "public",
                    "points": "public", 
                    "achievements": "public",
                    "events": "public"
                }
            ),
            User(
                username="sarah_johnson",
                email="sarah@example.com",
                hashed_password=get_password_hash("password123"),
                privacy_settings={
                    "email": "private",
                    "full_name": "public",
                    "teams": "public",
                    "points": "friends", 
                    "achievements": "public",
                    "events": "friends"
                }
            ),
            User(
                username="mike_peters",
                email="mike@example.com",
                hashed_password=get_password_hash("password123"),
                privacy_settings={
                    "email": "private",
                    "full_name": "friends",
                    "teams": "public",
                    "points": "public", 
                    "achievements": "public",
                    "events": "public"
                }
            ),
            User(
                username="emma_wilson",
                email="emma@example.com",
                hashed_password=get_password_hash("password123"),
                privacy_settings={
                    "email": "private",
                    "full_name": "private",
                    "teams": "friends",
                    "points": "private", 
                    "achievements": "friends",
                    "events": "private"
                }
            ),
            User(
                username="robert_brown",
                email="robert@example.com",
                hashed_password=get_password_hash("password123"),
                privacy_settings={
                    "email": "private",
                    "full_name": "friends",
                    "teams": "public",
                    "points": "public", 
                    "achievements": "public",
                    "events": "friends"
                }
            ),
        ]
        db.add_all(users)
        db.commit()

        default_league = League(
            name="Default League",
            slug="default",
            description="Default league for LeagueLedger demo data.",
            publisher_name="LeagueLedger",
            is_active=True
        )
        db.add(default_league)
        db.commit()
        
        # Create teams
        has_is_public = table_has_column(db.bind, 'teams', 'is_public')
        has_created_at = table_has_column(db.bind, 'teams', 'created_at')
        has_description = table_has_column(db.bind, 'teams', 'description')
        
        teams = []
        for i, name in enumerate(["Quiz Wizards", "Trivia Titans", "Beer Brainiacs", "Knowledge Knights"]):
            team_attrs = {"name": name, "league_id": default_league.id}
            if has_is_public:
                team_attrs["is_public"] = i % 2 == 1  # Alternate public/private
            if has_description:
                team_attrs["description"] = f"A team of quiz enthusiasts called {name}"
            teams.append(Team(**team_attrs))
        
        db.add_all(teams)
        db.commit()
        
        # Create team memberships
        has_joined_at = table_has_column(db.bind, 'team_membership', 'joined_at')
        
        memberships = []
        membership_data = [
            # Quiz Wizards
            (1, 1, True, True, 160),  # Admin user is team admin AND captain of Quiz Wizards
            (2, 1, True, True, 155),  # John is also admin AND captain
            (3, 1, False, False, 130),
            (4, 1, False, False, 90),
            (5, 1, False, False, 45),
            # Trivia Titans
            (2, 2, True, True, 150),  # John is admin AND captain of Trivia Titans
            (1, 2, False, False, 145),
            # Beer Brainiacs
            (3, 3, True, True, 120),  # Sarah is admin AND captain of Beer Brainiacs
        ]
        
        for user_id, team_id, is_admin, is_captain, days_ago in membership_data:
            membership_attrs = {
                "user_id": user_id,
                "team_id": team_id,
                "is_admin": is_admin,
                "is_captain": is_captain  # Added is_captain field
            }
            if has_joined_at:
                membership_attrs["joined_at"] = datetime.now() - timedelta(days=days_ago)
            memberships.append(TeamMembership(**membership_attrs))
        
        db.add_all(memberships)
        db.commit()
        
        # Create events for QR code linking
        events = [
            Event(name="Music Trivia Night", description="A night of musical quizzes", 
                  league_id=default_league.id,
                  event_date=datetime.now() - timedelta(days=60), 
                  location="Irish Rover Pub"),
            Event(name="History Night", description="Test your history knowledge", 
                  league_id=default_league.id,
                  event_date=datetime.now() - timedelta(days=45), 
                  location="Irish Rover Pub"),
            Event(name="Movie Trivia Night", description="All about cinema", 
                  league_id=default_league.id,
                  event_date=datetime.now() - timedelta(days=30), 
                  location="Irish Rover Pub"),
            Event(name="Sports Quiz", description="For sports enthusiasts", 
                  league_id=default_league.id,
                  event_date=datetime.now() - timedelta(days=15), 
                  location="Irish Rover Pub"),
            Event(name="General Knowledge", description="A bit of everything", 
                  league_id=default_league.id,
                  event_date=datetime.now() - timedelta(days=7), 
                  location="Irish Rover Pub"),
            Event(name="Irish Rover Pub Quiz April 2025", description="Monthly pub quiz", 
                  league_id=default_league.id,
                  event_date=datetime.now(), 
                  location="Irish Rover Pub")
        ]
        db.add_all(events)
        db.commit()
        
        # Create QR sets
        qr_sets = [
            QRSet(
                league_id=default_league.id,
                name="Standard Pub Quiz",
                description="Contains QR codes for 1st place (25 points), 2nd place (15 points), 3rd place (10 points), and 4th place (5 points)",
                created_by=1  # Admin user
            ),
            QRSet(
                league_id=default_league.id,
                name="Trivia Night with Achievements",
                description="Special trivia night with QR codes for winners and achievement codes for trivia categories",
                created_by=2  # John the quizmaster
            )
        ]
        db.add_all(qr_sets)
        db.commit()
        
        # Create QR codes (both used and unused)
        qr_codes = []
        
        # First, create some QR codes in sets (unused)
        # Standard Pub Quiz set
        qr_set_1 = qr_sets[0]
        qr_codes.extend([
            QRCode(
                league_id=default_league.id,
                code=str(uuid.uuid4()),
                points=25,
                title="1st Place",
                description="First place award (25 points)",
                achievement_name="First Place Winner",
                qr_set_id=qr_set_1.id,
                used=False
            ),
            QRCode(
                league_id=default_league.id,
                code=str(uuid.uuid4()),
                points=15,
                title="2nd Place",
                description="Second place award (15 points)",
                achievement_name="Second Place Winner",
                qr_set_id=qr_set_1.id,
                used=False
            ),
            QRCode(
                league_id=default_league.id,
                code=str(uuid.uuid4()),
                points=10,
                title="3rd Place",
                description="Third place award (10 points)",
                achievement_name="Third Place Winner",
                qr_set_id=qr_set_1.id,
                used=False
            ),
            QRCode(
                league_id=default_league.id,
                code=str(uuid.uuid4()),
                points=5,
                title="4th Place",
                description="Fourth place award (5 points)",
                achievement_name=None,
                qr_set_id=qr_set_1.id,
                used=False
            )
        ])
        
        # Trivia Night set with special achievements
        qr_set_2 = qr_sets[1]
        qr_codes.extend([
            QRCode(
                league_id=default_league.id,
                code=str(uuid.uuid4()),
                points=20,
                title="Trivia Champion",
                description="Overall winner of trivia night",
                achievement_name="Trivia Champion",
                qr_set_id=qr_set_2.id,
                used=False
            ),
            QRCode(
                league_id=default_league.id,
                code=str(uuid.uuid4()),
                points=0,
                title="Estimate Winner",
                description="Closest guess to the correct answer",
                achievement_name="Closest Guess Award",
                is_achievement_only=True,
                qr_set_id=qr_set_2.id,
                used=False
            ),
            QRCode(
                league_id=default_league.id,
                code=str(uuid.uuid4()),
                points=0,
                title="Film Buff",
                description="Most movie questions correct",
                achievement_name="Film Buff",
                is_achievement_only=True,
                qr_set_id=qr_set_2.id,
                used=False
            )
        ])
        
        # Now create some already used/redeemed QR codes
        for i in range(15):
            points = random.choice([5, 10, 15, 20, 25])
            team_id = random.randint(1, len(teams))
            user_id = random.randint(1, len(users))
            event_id = random.randint(1, len(events) - 1)  # Exclude the latest event
            
            achievement = None
            if points >= 15:  # Only high points get achievements
                achievement = random.choice(["Winner", "Top Scorer", "Quiz Master", None])
                
            redeemed_at = datetime.now() - timedelta(days=random.randint(7, 90))
            
            qr_codes.append(
                QRCode(
                    league_id=default_league.id,
                    code=f"TICKET{i:03d}",
                    points=points,
                    title=f"{points} Points Ticket",
                    achievement_name=achievement,
                    redeemed_by=user_id,
                    redeemed_at_team=team_id,
                    redeemed_at=redeemed_at,
                    event_id=event_id,
                    used=True
                )
            )
            
            # Create achievement record if applicable
            if achievement:
                team_achievement = TeamAchievement(
                    team_id=team_id,
                    name=achievement,
                    event_id=event_id,
                    achieved_at=redeemed_at,
                    qr_code_id=i + 1  # This will be assigned after the QR codes are committed
                )
                db.add(team_achievement)
        
        db.add_all(qr_codes)
        db.commit()
        
        print("Database seeded successfully!")
        
    except Exception as e:
        print(f"Error seeding database: {e}")
    finally:
        db.close()

if __name__ == "__main__":
    asyncio.run(init_db())
