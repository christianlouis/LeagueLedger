"""FROZEN legacy schema migrations - do not add anything here (issue #218).

Schema changes go through Alembic only (migrations/versions/, see
docs/development/database-migrations.md). This module is kept for exactly one
purpose: ``app.migrate`` runs ``run_migrations`` one last time on a database
that predates Alembic, so a straggling install gets the columns it is missing,
and then stamps the baseline revision. It is not run at startup anymore.

Note: the helpers inspect the module-level ``engine`` from app.db.
"""
from sqlalchemy import text, inspect, Column, String, JSON, MetaData, Table
from .db import engine

def table_exists(conn, table_name):
    """Check if a table exists in the database."""
    result = conn.execute(text(f"""
        SELECT COUNT(*) as count 
        FROM information_schema.tables 
        WHERE table_schema = DATABASE() 
        AND table_name = '{table_name}'
    """))
    return result.scalar() > 0

def column_exists(conn, table_name, column_name):
    """Check if a column exists in a table."""
    result = conn.execute(text(f"""
        SELECT COUNT(*) as count 
        FROM information_schema.columns 
        WHERE table_schema = DATABASE() 
        AND table_name = '{table_name}' 
        AND column_name = '{column_name}'
    """))
    return result.scalar() > 0

def apply_migrations():
    """Apply all pending database migrations."""
    
    # Check and add OAuth columns to users table
    try:
        with engine.connect() as conn:
            # Make sure tables exist before trying to alter them
            if not table_exists(conn, 'users'):
                print("Users table doesn't exist yet. Skipping OAuth columns migration.")
                return
            
            # Check if the OAuth columns exist
            if not column_exists(conn, 'users', 'is_oauth_user'):
                print("Adding OAuth columns to users table...")
                
                # Add the OAuth columns
                conn.execute(text("""
                    ALTER TABLE users 
                    ADD COLUMN is_oauth_user BOOLEAN DEFAULT FALSE,
                    ADD COLUMN oauth_id VARCHAR(255) NULL,
                    ADD COLUMN oauth_provider VARCHAR(50) NULL,
                    ADD COLUMN picture VARCHAR(255) NULL
                """))
                
                conn.commit()
                print("OAuth columns added successfully.")
            else:
                print("OAuth columns already exist in users table.")
            
            # Check if the is_admin column exists in the users table
            if not column_exists(conn, 'users', 'is_admin'):
                print("Adding is_admin column to users table...")
                
                # Add the is_admin column to users table
                conn.execute(text("""
                    ALTER TABLE users 
                    ADD COLUMN is_admin BOOLEAN DEFAULT FALSE
                """))
                
                conn.commit()
                print("is_admin column added successfully to users table.")
            else:
                print("is_admin column already exists in users table.")
            
            # Only proceed with teams table if it exists
            if table_exists(conn, 'teams'):
                # Check if the owner_id column exists in the teams table
                if not column_exists(conn, 'teams', 'owner_id'):
                    print("Adding owner_id column to teams table...")
                    
                    # Add the owner_id column to teams table
                    conn.execute(text("""
                        ALTER TABLE teams 
                        ADD COLUMN owner_id INT NULL,
                        ADD CONSTRAINT fk_teams_owner
                        FOREIGN KEY (owner_id) REFERENCES users(id)
                        ON DELETE SET NULL
                    """))
                    
                    conn.commit()
                    print("owner_id column added successfully to teams table.")
                else:
                    print("owner_id column already exists in teams table.")
            else:
                print("Teams table doesn't exist yet. Skipping teams migrations.")
                
    except Exception as e:
        print(f"Error applying migrations: {str(e)}")

def run_migrations(engine):
    """
    Run database migrations that can't be handled by SQLAlchemy's create_all()
    """
    # Create a MetaData object
    metadata = MetaData()
    metadata.bind = engine
    connection = engine.connect()
    
    try:
        print("Running migrations...")
        
        # Check if the columns already exist before adding them
        # Create league structures and attach existing records to a default league
        add_league_support(connection)

        # Add additional_oauth_providers column if it doesn't exist
        add_oauth_providers_column(connection)
        
        # Add first_name and last_name columns if they don't exist
        add_name_columns(connection)
        
        # Add privacy_settings column if it doesn't exist
        add_privacy_settings_column(connection)
        
        # Add picture_manually_deleted column if it doesn't exist
        add_picture_manually_deleted_column(connection)

        # Redemption counter for multi-use QR codes (S8)
        add_qr_use_count_column(connection)
        # Add result-booking columns to events (issue #187)
        add_event_result_columns(connection)

        # Placement-based league scoring settings on leagues (issue #187)
        add_league_scoring_columns(connection)

        # Score-sheet entry: rounds, estimate tie-break, draft/published nights
        add_score_sheet_columns(connection)

        # Publicans: extra rights for quizmasters (venue_publicans and
        # event_changes are new tables created by create_all)
        add_quizmaster_right_columns(connection)

        # Multi-pub: leagues belong to a pub or a pub group (pubs, pub_publicans,
        # pub_groups and pub_group_members are new tables created by create_all)
        add_multi_pub_columns(connection)

        # Player privacy: public display name of users (issue #215)
        add_user_display_name_column(connection)
        
        print("Migrations completed successfully")
        
    except Exception as e:
        print(f"Error during migrations: {str(e)}")
    finally:
        connection.close()

def add_oauth_providers_column(connection):
    """Add additional_oauth_providers column to users table"""
    try:
        # Use database-agnostic way to check if column exists
        inspector = inspect(engine)
        columns = [col['name'] for col in inspector.get_columns('users')]
        
        if 'additional_oauth_providers' not in columns:
            print("Adding additional_oauth_providers column to users table")
            
            # Add column with database-specific syntax
            if engine.name == 'sqlite':
                connection.execute(text("""
                    ALTER TABLE users
                    ADD COLUMN additional_oauth_providers JSON
                """))
            else:  # MySQL
                connection.execute(text("""
                    ALTER TABLE users
                    ADD COLUMN additional_oauth_providers JSON NULL
                """))
                
            connection.commit()
        else:
            print("Column additional_oauth_providers already exists")
    except Exception as e:
        print(f"Error adding additional_oauth_providers column: {str(e)}")

def add_league_support(connection):
    """Add leagues and backfill existing single-league data."""
    try:
        inspector = inspect(engine)
        tables = inspector.get_table_names()

        if 'leagues' not in tables:
            print("Creating leagues table")
            if engine.name == 'sqlite':
                connection.execute(text("""
                    CREATE TABLE leagues (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        name VARCHAR(100) UNIQUE NOT NULL,
                        slug VARCHAR(120) UNIQUE NOT NULL,
                        description TEXT,
                        publisher_name VARCHAR(100),
                        is_active BOOLEAN DEFAULT TRUE,
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    )
                """))
            else:
                connection.execute(text("""
                    CREATE TABLE leagues (
                        id INT AUTO_INCREMENT PRIMARY KEY,
                        name VARCHAR(100) UNIQUE NOT NULL,
                        slug VARCHAR(120) UNIQUE NOT NULL,
                        description TEXT,
                        publisher_name VARCHAR(100),
                        is_active BOOLEAN DEFAULT TRUE,
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
                    )
                """))
            connection.commit()

        league_id = ensure_default_league(connection)

        for table_name in ('teams', 'qr_sets', 'qr_codes', 'events'):
            add_nullable_league_id(connection, table_name)

        backfill_league_ids(connection, league_id)
        drop_global_team_name_unique(connection)
    except Exception as e:
        print(f"Error adding league support: {str(e)}")

def ensure_default_league(connection):
    """Return the default league id, creating it if needed."""
    row = connection.execute(
        text("SELECT id FROM leagues WHERE slug = :slug"),
        {"slug": "default"}
    ).first()
    if row:
        return row[0]

    connection.execute(
        text("""
            INSERT INTO leagues (name, slug, description, publisher_name, is_active)
            VALUES (:name, :slug, :description, :publisher_name, :is_active)
        """),
        {
            "name": "Default League",
            "slug": "default",
            "description": "Default league for existing LeagueLedger data.",
            "publisher_name": "LeagueLedger",
            "is_active": True,
        }
    )
    connection.commit()
    return connection.execute(
        text("SELECT id FROM leagues WHERE slug = :slug"),
        {"slug": "default"}
    ).scalar()

def add_nullable_league_id(connection, table_name):
    """Add a nullable league_id column to an existing table."""
    inspector = inspect(engine)
    if table_name not in inspector.get_table_names():
        return

    columns = [col['name'] for col in inspector.get_columns(table_name)]
    if 'league_id' in columns:
        print(f"Column league_id already exists in {table_name}")
        return

    print(f"Adding league_id column to {table_name}")
    if engine.name == 'sqlite':
        connection.execute(text(f"ALTER TABLE {table_name} ADD COLUMN league_id INTEGER NULL"))
    else:
        connection.execute(text(f"ALTER TABLE {table_name} ADD COLUMN league_id INT NULL"))
    connection.commit()

def backfill_league_ids(connection, default_league_id):
    """Attach legacy data to the default league."""
    inspector = inspect(engine)
    tables = inspector.get_table_names()

    for table_name in ('teams', 'qr_sets', 'events'):
        if table_name in tables and 'league_id' in [col['name'] for col in inspector.get_columns(table_name)]:
            connection.execute(
                text(f"UPDATE {table_name} SET league_id = :league_id WHERE league_id IS NULL"),
                {"league_id": default_league_id}
            )

    if 'qr_codes' in tables and 'league_id' in [col['name'] for col in inspector.get_columns('qr_codes')]:
        connection.execute(text("""
            UPDATE qr_codes
            SET league_id = (
                SELECT qr_sets.league_id
                FROM qr_sets
                WHERE qr_sets.id = qr_codes.qr_set_id
            )
            WHERE league_id IS NULL
            AND qr_set_id IS NOT NULL
        """))
        connection.execute(text("""
            UPDATE qr_codes
            SET league_id = (
                SELECT events.league_id
                FROM events
                WHERE events.id = qr_codes.event_id
            )
            WHERE league_id IS NULL
            AND event_id IS NOT NULL
        """))
        connection.execute(
            text("UPDATE qr_codes SET league_id = :league_id WHERE league_id IS NULL"),
            {"league_id": default_league_id}
        )

    connection.commit()

def drop_global_team_name_unique(connection):
    """Best-effort removal of the legacy global team-name uniqueness constraint."""
    if engine.name == 'sqlite':
        return

    inspector = inspect(engine)
    if 'teams' not in inspector.get_table_names():
        return

    for constraint in inspector.get_unique_constraints('teams'):
        if constraint.get('column_names') == ['name']:
            constraint_name = constraint.get('name')
            if constraint_name:
                print(f"Dropping global teams.name unique constraint {constraint_name}")
                connection.execute(text(f"ALTER TABLE teams DROP INDEX {constraint_name}"))
                connection.commit()
            break

def add_name_columns(connection):
    """Add first_name and last_name columns to users table"""
    try:
        # Use database-agnostic way to check if columns exist
        inspector = inspect(engine)
        columns = [col['name'] for col in inspector.get_columns('users')]
        
        # Add first_name if needed
        if 'first_name' not in columns:
            print("Adding first_name column to users table")
            connection.execute(text("""
                ALTER TABLE users
                ADD COLUMN first_name VARCHAR(50) NULL
            """))
            connection.commit()
        else:
            print("Column first_name already exists")
        
        # Add last_name if needed
        if 'last_name' not in columns:
            print("Adding last_name column to users table")
            connection.execute(text("""
                ALTER TABLE users
                ADD COLUMN last_name VARCHAR(50) NULL
            """))
            connection.commit()
        else:
            print("Column last_name already exists")
    except Exception as e:
        print(f"Error adding name columns: {str(e)}")

def add_privacy_settings_column(connection):
    """Add privacy_settings column to users table"""
    try:
        # Use database-agnostic way to check if column exists
        inspector = inspect(engine)
        columns = [col['name'] for col in inspector.get_columns('users')]
        
        if 'privacy_settings' not in columns:
            print("Adding privacy_settings column to users table")
            
            # Add column with database-specific syntax
            if engine.name == 'sqlite':
                connection.execute(text("""
                    ALTER TABLE users
                    ADD COLUMN privacy_settings JSON
                """))
            else:  # MySQL
                connection.execute(text("""
                    ALTER TABLE users
                    ADD COLUMN privacy_settings JSON NULL
                """))
                
            connection.commit()
            print("Successfully added privacy_settings column to users table")
        else:
            print("Column privacy_settings already exists")
    except Exception as e:
        print(f"Error adding privacy_settings column: {str(e)}")

def add_picture_manually_deleted_column(connection):
    """Add picture_manually_deleted column to users table"""
    try:
        # Use database-agnostic way to check if column exists
        inspector = inspect(engine)
        columns = [col['name'] for col in inspector.get_columns('users')]
        
        if 'picture_manually_deleted' not in columns:
            print("Adding picture_manually_deleted column to users table")
            
            # Add column with database-specific syntax
            if engine.name == 'sqlite':
                connection.execute(text("""
                    ALTER TABLE users
                    ADD COLUMN picture_manually_deleted BOOLEAN DEFAULT FALSE
                """))
            else:  # MySQL
                connection.execute(text("""
                    ALTER TABLE users
                    ADD COLUMN picture_manually_deleted BOOLEAN DEFAULT FALSE
                """))
                
            connection.commit()
            print("Successfully added picture_manually_deleted column to users table")
        else:
            print("Column picture_manually_deleted already exists")
    except Exception as e:
        print(f"Error adding picture_manually_deleted column: {str(e)}")


def add_qr_use_count_column(connection):
    """Add qr_codes.use_count and initialise it from the legacy ``used`` flag."""
    try:
        inspector = inspect(connection)
        if 'qr_codes' not in inspector.get_table_names():
            return
        columns = [col['name'] for col in inspector.get_columns('qr_codes')]
        if 'use_count' in columns:
            return
        print("Adding use_count column to qr_codes table")
        connection.execute(text("ALTER TABLE qr_codes ADD COLUMN use_count INTEGER NOT NULL DEFAULT 0"))
        connection.execute(text("UPDATE qr_codes SET use_count = 1 WHERE used = 1"))
        connection.commit()
    except Exception as e:
        print(f"Error adding use_count column: {str(e)}")
EVENT_RESULT_COLUMNS = {
    'source': 'VARCHAR(30) NULL',
    'external_id': 'VARCHAR(128) NULL',
    'payload_hash': 'VARCHAR(64) NULL',
    'quizmaster_id': 'INTEGER NULL',
    'quizmaster_name': 'VARCHAR(100) NULL',
}


def add_event_result_columns(connection, bind=None):
    """Add quiz-result booking columns and the idempotency index to events.

    The ``event_results`` and ``league_quizmasters`` tables are new and are
    created by ``Base.metadata.create_all``; only the existing ``events`` table
    needs to be altered.
    """
    bind = bind or engine
    try:
        inspector = inspect(bind)
        if 'events' not in inspector.get_table_names():
            return

        columns = [col['name'] for col in inspector.get_columns('events')]
        for column_name, ddl in EVENT_RESULT_COLUMNS.items():
            if column_name not in columns:
                print(f"Adding {column_name} column to events table")
                connection.execute(text(f"ALTER TABLE events ADD COLUMN {column_name} {ddl}"))
                connection.commit()

        index_names = {index.get('name') for index in inspector.get_indexes('events')}
        index_names |= {uc.get('name') for uc in inspector.get_unique_constraints('events')}
        if '_event_source_external_uc' not in index_names:
            print("Adding unique index on events(source, external_id)")
            connection.execute(text(
                "CREATE UNIQUE INDEX _event_source_external_uc ON events (source, external_id)"
            ))
            connection.commit()
    except Exception as e:
        print(f"Error adding event result columns: {str(e)}")


LEAGUE_SCORING_COLUMNS = {
    'placement_points': 'JSON NULL',
    'qr_points_tiebreaker': 'BOOLEAN NOT NULL DEFAULT FALSE',
}


def add_league_scoring_columns(connection, bind=None):
    """Add the per-league placement table and QR tiebreaker switch.

    ``placement_points`` stays NULL for existing leagues, which means the
    default table (10, 8, 6, 5, 4, 3, 2, 1) applies.
    """
    bind = bind or engine
    try:
        inspector = inspect(bind)
        if 'leagues' not in inspector.get_table_names():
            return
        columns = [col['name'] for col in inspector.get_columns('leagues')]
        for column_name, ddl in LEAGUE_SCORING_COLUMNS.items():
            if column_name not in columns:
                print(f"Adding {column_name} column to leagues table")
                connection.execute(text(f"ALTER TABLE leagues ADD COLUMN {column_name} {ddl}"))
                connection.commit()
    except Exception as e:
        print(f"Error adding league scoring columns: {str(e)}")


SCORE_SHEET_COLUMNS = {
    'events': {'status': "VARCHAR(20) NOT NULL DEFAULT 'published'"},
    'event_results': {'round_scores': 'JSON NULL', 'tiebreak': 'FLOAT NULL'},
    'leagues': {'result_rounds': 'INTEGER NULL'},
}


def add_score_sheet_columns(connection, bind=None):
    """Add round scores, the estimate tie-break and the draft status.

    Existing nights become "published" so the tables stay unchanged.
    """
    bind = bind or engine
    try:
        inspector = inspect(bind)
        tables = inspector.get_table_names()
        for table_name, wanted in SCORE_SHEET_COLUMNS.items():
            if table_name not in tables:
                continue
            columns = [col['name'] for col in inspector.get_columns(table_name)]
            for column_name, ddl in wanted.items():
                if column_name not in columns:
                    print(f"Adding {column_name} column to {table_name} table")
                    connection.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {ddl}"))
                    connection.commit()
    except Exception as e:
        print(f"Error adding score sheet columns: {str(e)}")


QUIZMASTER_RIGHT_COLUMNS = {
    'can_edit_all_nights': 'BOOLEAN NOT NULL DEFAULT FALSE',
    'can_merge_teams': 'BOOLEAN NOT NULL DEFAULT FALSE',
    'created_by': 'INTEGER NULL',
}


def add_quizmaster_right_columns(connection, bind=None):
    """Add the publican-granted extra rights to league_quizmasters."""
    bind = bind or engine
    try:
        inspector = inspect(bind)
        if 'league_quizmasters' not in inspector.get_table_names():
            return
        columns = [col['name'] for col in inspector.get_columns('league_quizmasters')]
        for column_name, ddl in QUIZMASTER_RIGHT_COLUMNS.items():
            if column_name not in columns:
                print(f"Adding {column_name} column to league_quizmasters table")
                connection.execute(text(f"ALTER TABLE league_quizmasters ADD COLUMN {column_name} {ddl}"))
                connection.commit()
    except Exception as e:
        print(f"Error adding quizmaster right columns: {str(e)}")


MULTI_PUB_COLUMNS = {
    'pub_id': 'INTEGER NULL',
    'pub_group_id': 'INTEGER NULL',
}


def add_multi_pub_columns(connection, bind=None):
    """Link leagues to a pub (house league) or a pub group (group league).

    Plain nullable columns: existing leagues keep working unchanged. The ORM
    handles the relationship; no FK constraint is added to existing tables.
    """
    bind = bind or engine
    try:
        inspector = inspect(bind)
        if 'leagues' not in inspector.get_table_names():
            return
        columns = [col['name'] for col in inspector.get_columns('leagues')]
        for column_name, ddl in MULTI_PUB_COLUMNS.items():
            if column_name not in columns:
                print(f"Adding {column_name} column to leagues table")
                connection.execute(text(f"ALTER TABLE leagues ADD COLUMN {column_name} {ddl}"))
                connection.commit()
    except Exception as e:
        print(f"Error adding multi-pub columns: {str(e)}")


def add_user_display_name_column(connection, bind=None):
    """Public display name of a user (issue #215): nullable, empty = username."""
    bind = bind or engine
    try:
        inspector = inspect(bind)
        if 'users' not in inspector.get_table_names():
            return
        columns = [col['name'] for col in inspector.get_columns('users')]
        if 'display_name' not in columns:
            print("Adding display_name column to users table")
            connection.execute(text("ALTER TABLE users ADD COLUMN display_name VARCHAR(40) NULL"))
            connection.commit()
    except Exception as e:
        print(f"Error adding user display_name column: {str(e)}")
