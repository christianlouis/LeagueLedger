#!/usr/bin/env python3
"""Database schema migrations, run as their own step before the app starts (#218).

    python -m app.migrate

Exits non-zero on failure, so the container does not start the app on top of
a half-migrated database. The Dockerfile runs it before uvicorn.

Three cases:

* **Managed** (``alembic_version`` exists): ``alembic upgrade head``.
* **Empty database**: ``alembic upgrade head``. The baseline revision creates
  every table (and the default league), later revisions run on top.
* **Pre-Alembic database** (app tables, no ``alembic_version``), i.e. production
  before the first deploy with Alembic:

  1. create baseline tables that are missing (no-op on an up-to-date install,
     same as the old ``create_all`` at startup),
  2. run the frozen legacy migrations from app/db_migrations.py one last time,
     so a straggling install gets the columns it is still missing,
  3. ``alembic stamp 0001_baseline`` (writes only the version row),
  4. ``alembic upgrade head``.

  Every step is idempotent: if the process dies before the stamp, the next run
  simply repeats them.

Concurrent runs (several replicas starting at the same time) are serialised
by a database lock: ``GET_LOCK`` on MySQL, a session-level advisory lock
(``pg_advisory_lock``) on PostgreSQL. The second process waits, then finds the
database at head and does nothing.

PostgreSQL (#183) is only ever set up by Alembic from an empty database (data
comes over with ``python -m app.tools.mysql_to_postgres``), so the pre-Alembic path
with the frozen MySQL-era helpers is refused there.
"""
import contextlib
import logging
import os
import sys
import time
from pathlib import Path

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text
from sqlalchemy import types as sa_types
from sqlalchemy.engine import Engine

logger = logging.getLogger("app.migrate")

ROOT = Path(__file__).resolve().parent.parent
ALEMBIC_INI = ROOT / "alembic.ini"
BASELINE_REVISION = "0001_baseline"
LOCK_NAME = "leagueledger_schema_migration"
LOCK_TIMEOUT_SECONDS = 600  # migrations: a long one on another pod is waited for
# pg_advisory_lock takes a bigint key: a fixed, arbitrary one for this app
# ("LLmigrat" as bytes), so other apps sharing the server never collide.
PG_LOCK_KEY = 0x4C4C6D6967726174
PG_LOCK_POLL_SECONDS = 1.0
VERSION_TABLE = "alembic_version"
# PostgreSQL-only expression indexes (revision 0015, lower(column)); not in the
# models, so autogenerate must not propose dropping them.
CASE_INSENSITIVE_INDEX_PREFIX = "uq_ci_"

MANAGED = "managed"
EMPTY = "empty"
LEGACY = "legacy"


class LockTimeout(RuntimeError):
    """The migration lock was not free within the timeout."""


def alembic_config() -> Config:
    config = Config(str(ALEMBIC_INI))
    # Keep the app's logging setup; alembic.ini's [loggers] is for the CLI.
    config.attributes["configure_logger"] = False
    return config


def head_revision(config: Config | None = None) -> str:
    return ScriptDirectory.from_config(config or alembic_config()).get_current_head()


def _app_table_names() -> set:
    from .models import Base

    return set(Base.metadata.tables)


def database_state(connection) -> str:
    tables = set(inspect(connection).get_table_names())
    if VERSION_TABLE in tables:
        return MANAGED
    if tables & _app_table_names():
        return LEGACY
    return EMPTY


def current_revision(connection) -> str | None:
    return MigrationContext.configure(connection).get_current_revision()


@contextlib.contextmanager
def migration_lock(engine: Engine, timeout: float = LOCK_TIMEOUT_SECONDS):
    """Database-wide lock around the whole migration (MySQL, PostgreSQL); a no-op on SQLite."""
    if engine.dialect.name == "mysql":
        with engine.connect() as lock_connection:
            got = lock_connection.execute(
                text("SELECT GET_LOCK(:name, :timeout)"), {"name": LOCK_NAME, "timeout": int(timeout)}
            ).scalar()
            if got != 1:
                raise LockTimeout(f"Could not get the migration lock {LOCK_NAME!r} within {timeout}s")
            try:
                yield
            finally:
                lock_connection.execute(text("SELECT RELEASE_LOCK(:name)"), {"name": LOCK_NAME})
        return
    if engine.dialect.name == "postgresql":
        with engine.connect() as lock_connection:
            # Session-level lock, so it survives the commits of the migration
            # connections; polled with pg_try_advisory_lock to honour the timeout.
            deadline = time.monotonic() + timeout
            while True:
                got = lock_connection.execute(text("SELECT pg_try_advisory_lock(:key)"), {"key": PG_LOCK_KEY}).scalar()
                lock_connection.commit()
                if got:
                    break
                if time.monotonic() >= deadline:
                    raise LockTimeout(f"Could not get the migration lock {LOCK_NAME!r} within {timeout}s")
                logger.info("Another process holds the migration lock, waiting")
                time.sleep(PG_LOCK_POLL_SECONDS)
            try:
                yield
            finally:
                lock_connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": PG_LOCK_KEY})
                lock_connection.commit()
        return
    yield


def _run(engine: Engine, config: Config, fn, *args) -> None:
    """Run an alembic command on its own committed connection."""
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        try:
            fn(config, *args)
        finally:
            config.attributes.pop("connection", None)


def _create_baseline_tables(engine: Engine, config: Config) -> None:
    baseline = ScriptDirectory.from_config(config).get_revision(BASELINE_REVISION).module
    with engine.begin() as connection:
        baseline.create_schema(Operations(MigrationContext.configure(connection)))


def _run_legacy_migrations(engine: Engine) -> None:
    from . import db_migrations

    db_migrations.run_migrations(engine)


# MySQL picks the smallest BLOB type that holds the requested length.
_MYSQL_BLOB_LIMITS = ((255, "TINYBLOB"), (65535, "BLOB"), (16777215, "MEDIUMBLOB"))


def compare_type(context, inspected_column, metadata_column, inspected_type, metadata_type):
    """Alembic type comparison with one MySQL fix: ``LargeBinary(length=n)``.

    ``LargeBinary(16 MiB)`` is created as LONGBLOB, which Alembic's default
    comparison reports as a change. Returns False (same), True (different) or
    None (let Alembic decide).
    """
    if context.dialect.name == "mysql" and isinstance(metadata_type, sa_types.LargeBinary):
        length = getattr(metadata_type, "length", None)
        expected = "BLOB" if length is None else next(
            (name for limit, name in _MYSQL_BLOB_LIMITS if length <= limit), "LONGBLOB"
        )
        return type(inspected_type).__name__.upper() != expected
    return None


def include_object(obj, name, type_, reflected, compare_to):
    """Autogenerate filter shared by migrations/env.py and :func:`schema_drift`.

    * Tables the models do not know (left by very old releases, e.g.
      ``qr_tickets``) hold old data; an autogenerated migration never drops them.
    * The PostgreSQL-only ``uq_ci_*`` indexes on ``lower(column)`` (0015).
    """
    if reflected and compare_to is None:
        if type_ == "table":
            return False
        if type_ == "index" and (name or "").startswith(CASE_INSENSITIVE_INDEX_PREFIX):
            return False
    return True


def schema_drift(engine: Engine) -> list:
    """Differences between app.models and the database (alembic autogenerate compare)."""
    from .models import Base

    with engine.connect() as connection:
        context = MigrationContext.configure(
            connection, opts={"compare_type": compare_type, "include_object": include_object})
        diffs = compare_metadata(context, Base.metadata)
    # Tables the models do not know (left by very old releases) are never touched.
    return [d for d in diffs if not (isinstance(d, tuple) and d[0] == "remove_table")]


def migrate(engine: Engine | None = None) -> str:
    """Bring the database to the latest revision. Returns the state found."""
    if engine is None:
        from .db import engine
    config = alembic_config()
    with migration_lock(engine):
        with engine.connect() as connection:
            state = database_state(connection)
        logger.info("Database state before migration: %s", state)

        if state == LEGACY and engine.dialect.name == "postgresql":
            raise RuntimeError(
                "PostgreSQL database has app tables but no alembic_version table. PostgreSQL is set up "
                "by Alembic from an empty database only; see docs/deployment/postgresql.md."
            )
        if state == LEGACY:
            logger.info("Database predates Alembic: legacy catch-up, then stamping %s", BASELINE_REVISION)
            _create_baseline_tables(engine, config)
            _run_legacy_migrations(engine)
            _run(engine, config, command.stamp, BASELINE_REVISION)
            for diff in schema_drift(engine):
                # Informational: the old ad-hoc ALTERs did not always match the
                # models exactly (nullability, indexes). Nothing is changed here.
                logger.warning("Schema differs from the models (not changed): %s", diff)

        _run(engine, config, command.upgrade, "head")

        with engine.connect() as connection:
            revision = current_revision(connection)
        logger.info("Database is at revision %s", revision)
        return state


def is_managed_and_current(engine: Engine) -> tuple:
    """(managed, at_head) for the startup check in app/db_init.py."""
    with engine.connect() as connection:
        if database_state(connection) != MANAGED:
            return False, False
        return True, current_revision(connection) == head_revision()


def wait_for_database(engine: Engine, timeout_seconds: float, interval: float = 2.0) -> None:
    deadline = time.monotonic() + timeout_seconds
    while True:
        try:
            with engine.connect() as connection:
                connection.execute(text("SELECT 1"))
            return
        except Exception as exc:
            if time.monotonic() >= deadline:
                raise
            logger.warning("Database not reachable yet (%s), retrying in %ss", exc.__class__.__name__, interval)
            time.sleep(interval)


def main(engine: Engine | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s [%(name)s] %(message)s")
    if engine is None:
        from .db import engine
    from .db import describe
    logger.info("Migrating %s", describe(engine.url))
    try:
        wait_for_database(engine, float(os.environ.get("MIGRATE_DB_WAIT_SECONDS", "120")))
        migrate(engine)
    except Exception:
        logger.exception("Database migration failed")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
