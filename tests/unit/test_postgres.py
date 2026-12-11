"""PostgreSQL: migrations, the migration lock and the MySQL copy tool on a real server (#183).

Skipped unless ``LL_TEST_POSTGRES_URL`` points to a PostgreSQL server whose
user may create databases (CI job ``migrations-postgres``), e.g.::

    LL_TEST_POSTGRES_URL=postgresql://postgres@127.0.0.1:5432/postgres \\
        python -m pytest -m postgres tests/unit

With ``LL_TEST_MYSQL_URL`` (a MySQL server, same rules) the copy test reads
from MySQL; otherwise from a SQLite file.
"""
import os
import threading
import uuid

import pytest
from sample_data import seed
from sqlalchemy import create_engine, func, inspect, select, text
from sqlalchemy.orm import Session

from app import migrate
from app.db import normalize_url
from app.models import Base, League, Team, User
from app.tools import mysql_to_postgres as tool

PG_URL = os.environ.get("LL_TEST_POSTGRES_URL")
MYSQL_URL = os.environ.get("LL_TEST_MYSQL_URL")

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(not PG_URL, reason="LL_TEST_POSTGRES_URL not set"),
]


def _fresh_database(server_url: str):
    """Create a uniquely named database on the server; returns (engine, drop)."""
    url = normalize_url(server_url)
    name = f"ll_test_{uuid.uuid4().hex[:10]}"
    admin = create_engine(url, isolation_level="AUTOCOMMIT")
    quote = admin.dialect.identifier_preparer.quote
    with admin.connect() as conn:
        conn.execute(text(f"CREATE DATABASE {quote(name)}"))
    engine = create_engine(url.set(database=name), hide_parameters=True)

    def drop():
        engine.dispose()
        with admin.connect() as conn:
            if admin.dialect.name == "postgresql":
                conn.execute(text(f"DROP DATABASE IF EXISTS {quote(name)} WITH (FORCE)"))
            else:
                conn.execute(text(f"DROP DATABASE IF EXISTS {quote(name)}"))
        admin.dispose()

    return engine, drop


@pytest.fixture()
def pg():
    engine, drop = _fresh_database(PG_URL)
    yield engine
    drop()


@pytest.fixture()
def source(tmp_path):
    if MYSQL_URL:
        engine, drop = _fresh_database(MYSQL_URL)
    else:
        engine = create_engine(f"sqlite:///{tmp_path / 'source.db'}")
        drop = engine.dispose
    migrate.migrate(engine)
    seed(engine)
    yield engine
    drop()


def copy(source, target, **kwargs):
    """The copy tool; a SQLite source (no LL_TEST_MYSQL_URL) needs the MySQL rule switched off."""
    return tool.copy_database(source, target, require_mysql_to_postgres=source.dialect.name == "mysql", **kwargs)


def _version(engine):
    with engine.connect() as conn:
        return migrate.current_revision(conn)


# --------------------------------------------------------------------------- #
# Migrations
# --------------------------------------------------------------------------- #

def test_empty_postgres_is_migrated_to_head_and_matches_the_models(pg):
    assert migrate.migrate(pg) == migrate.EMPTY
    assert _version(pg) == migrate.head_revision()
    assert set(Base.metadata.tables) <= set(inspect(pg).get_table_names())
    assert migrate.schema_drift(pg) == []
    with pg.connect() as conn:
        assert conn.execute(text("SELECT slug FROM leagues")).scalars().all() == ["default"]
    # Second run: nothing to do.
    assert migrate.migrate(pg) == migrate.MANAGED
    assert _version(pg) == migrate.head_revision()


def test_replicas_starting_together_migrate_once(pg):
    results, errors = [], []

    def run():
        try:
            results.append(migrate.migrate(pg))
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert sorted(results) == [migrate.EMPTY, migrate.MANAGED, migrate.MANAGED]
    assert _version(pg) == migrate.head_revision()
    with pg.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM alembic_version")).scalar() == 1
        assert conn.execute(text("SELECT COUNT(*) FROM leagues")).scalar() == 1


def test_migration_lock_waits_for_the_holder_and_times_out(pg):
    with pg.connect() as holder:
        assert holder.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": migrate.PG_LOCK_KEY}).scalar()
        with pytest.raises(RuntimeError, match="migration lock"):
            with migrate.migration_lock(pg, timeout=1):
                pass
        holder.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": migrate.PG_LOCK_KEY})
    with migrate.migration_lock(pg, timeout=1):
        pass


def test_tables_without_alembic_are_refused_on_postgres(pg):
    Base.metadata.create_all(pg)
    with pytest.raises(RuntimeError, match="no alembic_version"):
        migrate.migrate(pg)


# --------------------------------------------------------------------------- #
# Copy tool
# --------------------------------------------------------------------------- #

def _counts(engine):
    with engine.connect() as conn:
        return {t.name: conn.execute(select(func.count()).select_from(t)).scalar()
                for t in Base.metadata.sorted_tables}


def test_copy_into_postgres_preserves_ids_types_and_resets_sequences(source, pg):
    migrate.migrate(pg)
    reports = copy(source, pg)
    assert all(r.ok for r in reports), tool.summary(reports)
    assert _counts(pg) == _counts(source)

    with Session(pg) as db:
        christian = db.query(User).filter(User.username == "Christian").one()
        assert christian.is_admin is True and christian.night_mail_opt_in is True
        assert christian.privacy_settings == {"email": "private", "teams": "public"}
        assert db.query(User).filter(User.username == "jörg").one().is_active is False
        max_ids = {t: db.execute(text(f"SELECT MAX(id) FROM {t}")).scalar() for t in ("users", "leagues", "teams")}
        # New rows continue after the copied ids instead of colliding with them.
        user = User(username="new", email="new@example.org")
        league = League(name="Neue Liga", slug="neu")
        db.add_all([user, league])
        db.flush()
        team = Team(name="Neu", league_id=league.id)
        db.add(team)
        db.commit()
        assert user.id == max_ids["users"] + 1
        assert league.id == max_ids["leagues"] + 1
        assert team.id == max_ids["teams"] + 1
        logo = db.execute(text("SELECT logo_png FROM venue_brands")).scalar()
        assert bytes(logo).startswith(b"\x89PNG") and len(logo) == 264


def test_copy_refuses_a_non_empty_postgres_target(source, pg):
    migrate.migrate(pg)
    copy(source, pg)
    with pytest.raises(tool.CopyRefused, match="not empty"):
        copy(source, pg)
    reports = copy(source, pg, truncate=True)
    assert all(r.ok for r in reports)
    assert _counts(pg) == _counts(source)


# --------------------------------------------------------------------------- #
# Queries that MySQL's case-insensitive collation used to cover
# --------------------------------------------------------------------------- #

def test_case_insensitive_lookups_on_postgres(source, pg):
    from app.players import find_user_for_name
    from app.team_claim import resolve_team_choice

    migrate.migrate(pg)
    copy(source, pg)
    with Session(pg) as db:
        christian = find_user_for_name(db, "christian")
        assert christian.username == "Christian"
        league = db.query(League).filter(League.slug == "rover").one()
        team = resolve_team_choice(db, christian, league.id, None, "quizzy mcquizface")
        assert team.name == "Quizzy McQuizface"  # the existing team, not a new one
        # Login looks up username or e-mail without regard to case (app/views/auth.py).
        hit = db.query(User).filter(
            (func.lower(User.username) == "CHRISTIAN@example.ORG".lower())
            | (func.lower(User.email) == "CHRISTIAN@example.ORG".lower())
        ).one()
        assert hit.username == "Christian"


# --------------------------------------------------------------------------- #
# Review follow-ups (#183)
# --------------------------------------------------------------------------- #

CI_INDEXES = {"uq_ci_users_username", "uq_ci_users_email", "uq_ci_leagues_name", "uq_ci_pubs_name",
              "uq_ci_pub_groups_name", "uq_ci_teams_league_name", "uq_ci_seasons_league_name"}


def _ci_indexes(engine):
    with engine.connect() as conn:
        return set(conn.execute(text("SELECT indexname FROM pg_indexes WHERE indexname LIKE 'uq_ci_%'")).scalars())


def test_case_insensitive_unique_indexes_on_postgres(pg):
    from sqlalchemy.exc import IntegrityError

    migrate.migrate(pg)
    assert _ci_indexes(pg) == CI_INDEXES
    assert migrate.schema_drift(pg) == []  # autogenerate ignores them
    with Session(pg) as db:
        league = db.query(League).one()
        db.add_all([User(username="Christian", email="c@example.org"), Team(name="Quizzy", league_id=league.id)])
        db.commit()
        for duplicate in (User(username="CHRISTIAN", email="other@example.org"),
                          User(username="other", email="C@Example.ORG"),
                          Team(name="quizzy", league_id=league.id),
                          League(name=league.name.upper(), slug="other")):
            db.add(duplicate)
            with pytest.raises(IntegrityError):
                db.flush()
            db.rollback()
        other = League(name="Andere Liga", slug="andere")
        db.add(other)
        db.flush()
        db.add(Team(name="quizzy", league_id=other.id))  # same name in another league is fine
        db.commit()


def test_case_insensitive_revision_refuses_existing_duplicates(pg):
    from alembic import command

    config = migrate.alembic_config()
    migrate.migrate(pg)
    migrate._run(pg, config, command.downgrade, "0014_admin_audit")
    assert _ci_indexes(pg) == set()
    with pg.begin() as conn:
        conn.execute(text("INSERT INTO users (username, email) VALUES ('Anna', 'a1@example.org'), "
                          "('anna', 'a2@example.org')"))
    with pytest.raises(RuntimeError, match=r"users\.username has values that differ only in upper/lower case"):
        migrate.migrate(pg)
    assert _ci_indexes(pg) == set()


def test_copy_reports_sqlstate_and_constraint_on_postgres(tmp_path, pg):
    # SQLite source: MySQL itself refuses names that differ only in case.
    source = create_engine(f"sqlite:///{tmp_path / 'ci-source.db'}")
    migrate.migrate(source)
    seed(source)
    migrate.migrate(pg)
    with source.begin() as conn:
        conn.execute(text("INSERT INTO users (id, username, email) VALUES (99, 'CHRISTIAN', 'x@example.org')"))
    with pytest.raises(tool.CopyRefused) as info:
        copy(source, pg)
    source.dispose()
    message = str(info.value)
    assert "users" in message and "SQLSTATE 23505" in message and "uq_ci_users_username" in message
    assert "x@example.org" not in message


def test_json_sql_null_stays_sql_null_on_postgres(source, pg):
    migrate.migrate(pg)
    with source.begin() as conn:
        conn.execute(text("UPDATE users SET privacy_settings = NULL WHERE username = 'jörg'"))
    copy(source, pg)
    with pg.connect() as conn:
        assert conn.execute(text("SELECT privacy_settings IS NULL FROM users WHERE username = 'jörg'")).scalar()
        assert conn.execute(text("SELECT privacy_settings ->> 'email' FROM users "
                                 "WHERE username = 'Christian'")).scalar() == "private"


def test_live_source_writes_during_the_copy_still_verify(monkeypatch, pg):
    """Rehearsal against running production: the source keeps changing during the copy."""
    if MYSQL_URL:
        live, drop = _fresh_database(MYSQL_URL)
    else:
        live, drop = _fresh_database(PG_URL)  # a second PostgreSQL database stands in for MySQL
    try:
        migrate.migrate(live)
        seed(live)
        migrate.migrate(pg)
        original = tool._copy_table

        def writing(src, dst, table, *args):
            if table.name == "users":
                with live.begin() as conn:
                    conn.execute(text("INSERT INTO leagues (name, slug, is_active) VALUES ('Live', 'live', true)"))
                    conn.execute(text("INSERT INTO pub_tables (pub_id, label, seats) VALUES (1, 'Neu', 2)"))
            return original(src, dst, table, *args)

        monkeypatch.setattr(tool, "_copy_table", writing)
        reports = tool.copy_database(live, pg, require_mysql_to_postgres=False)
        assert all(r.ok for r in reports), tool.summary(reports)
        assert _counts(live)["leagues"] == _counts(pg)["leagues"] + 1
    finally:
        drop()


def test_startup_seeding_does_not_wait_long_for_the_lock(pg, caplog):
    import time

    from app import db_init

    with pg.connect() as holder:
        assert holder.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": migrate.PG_LOCK_KEY}).scalar()
        started = time.monotonic()
        with caplog.at_level("WARNING"):
            db_init.seed_startup_data(pg, lock_timeout=1)
        assert time.monotonic() - started < 10
        assert "Startup data steps skipped" in caplog.text
        holder.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": migrate.PG_LOCK_KEY})
