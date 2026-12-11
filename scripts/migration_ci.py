#!/usr/bin/env python3
"""Helpers for the MySQL/PostgreSQL migration jobs in CI (.github/workflows/python-tests.yml).

    python scripts/migration_ci.py create-db NAME   # CREATE DATABASE (needs a privileged DB_USER; MySQL or PostgreSQL)
    python scripts/migration_ci.py seed-sample      # a few rows in the main tables (tests/unit/sample_data.py)
    python scripts/migration_ci.py build-legacy     # schema the pre-Alembic way: create_all + legacy migrations
    python scripts/migration_ci.py dump FILE [--strip-fk-names]   # SHOW CREATE TABLE of every table except alembic_version
    python scripts/migration_ci.py assert-state STATE   # managed / legacy / empty
    python scripts/migration_ci.py simulate-prod-drift  # drop the indexes/FKs/unique that production lacks (0003)
    python scripts/migration_ci.py add-orphans          # rows that block FKs / the teams unique constraint
    python scripts/migration_ci.py assert-orphans       # 0003 skipped/repaired exactly what it should

The database comes from the usual DATABASE_URL / DB_* environment variables (see app/db.py).
"""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import create_engine, inspect, text  # noqa: E402


def create_db(name: str) -> None:
    from app import db

    if not re.fullmatch(r"[A-Za-z0-9_]+", name):
        raise SystemExit(f"invalid database name {name!r}")
    url = db.SQLALCHEMY_DATABASE_URL
    if url.get_backend_name() == "postgresql":
        engine = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
        with engine.connect() as conn:
            if not conn.execute(text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": name}).scalar():
                conn.execute(text(f'CREATE DATABASE "{name}"'))
        return
    with create_engine(url.set(database="")).connect() as conn:
        conn.execute(text(f"CREATE DATABASE IF NOT EXISTS `{name}`"))


def seed_sample() -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tests" / "unit"))
    from sample_data import seed

    from app.db import engine

    counts = seed(engine)
    print(f"sample rows inserted: {sum(counts.values())}")


def build_legacy() -> None:
    from app.db import engine
    from app.db_migrations import run_migrations
    from app.models import Base

    Base.metadata.create_all(bind=engine)
    run_migrations(engine)


def _sort_lines(body: list, prefixes: tuple) -> list:
    """Sort the lines starting with one of ``prefixes`` among themselves, in place."""
    matches = [line.lstrip().startswith(prefixes) for line in body]
    ordered = iter(sorted(line for line, m in zip(body, matches, strict=True) if m))
    return [next(ordered) if m else line for line, m in zip(body, matches, strict=True)]


def normalise(ddl: str, strip_fk_names: bool = False) -> str:
    """Sort the index lines of a CREATE TABLE; columns and constraints keep their order.

    create_all creates a table's indexes in set order (differs between runs),
    and MySQL lists them in creation order. That order carries no meaning.

    ``strip_fk_names``: drop MySQL's generated ``<table>_ibfk_N`` names and sort
    the foreign key lines. A key added later by ALTER gets the next free
    number, which says nothing about the schema (Alembic ignores FK names too).
    """
    first, *body, last = ddl.split("\n")
    body = [line.rstrip(",") for line in body]
    body = _sort_lines(body, ("KEY ", "UNIQUE KEY ", "FULLTEXT KEY "))
    if strip_fk_names:
        body = [re.sub(r"CONSTRAINT `\w+_ibfk_\d+` ", "CONSTRAINT ", line) for line in body]
        body = _sort_lines(body, ("CONSTRAINT ",))
    return "\n".join([first, *body, last])


def dump(path: str, *flags: str) -> None:
    from app.db import engine

    unknown = set(flags) - {"--strip-fk-names"}
    if unknown:
        raise SystemExit(f"unknown dump options: {sorted(unknown)}")

    lines = []
    with engine.connect() as conn:
        for table in sorted(inspect(conn).get_table_names()):
            if table == "alembic_version":
                continue
            ddl = conn.execute(text(f"SHOW CREATE TABLE `{table}`")).one()[1]
            ddl = re.sub(r" AUTO_INCREMENT=\d+", "", ddl)
            lines.append(normalise(ddl, strip_fk_names="--strip-fk-names" in flags) + ";\n")
    Path(path).write_text("\n".join(lines))
    print(f"{len(lines)} tables written to {path}")


def assert_state(expected: str) -> None:
    from app.db import engine
    from app.migrate import database_state

    with engine.connect() as conn:
        state = database_state(conn)
    print(f"database state: {state}")
    if state != expected:
        raise SystemExit(f"expected database state {expected!r}, got {state!r}")


def _align_revision():
    """The module of revision 0003 (its specs say what production lacks)."""
    from alembic.script import ScriptDirectory

    from app.migrate import alembic_config

    return ScriptDirectory.from_config(alembic_config()).get_revision("0003_align_legacy_schema").module


def simulate_prod_drift() -> None:
    """Make a freshly built legacy database look like production before 0003.

    Production got these columns from plain ALTER TABLE ADD COLUMN: no index,
    no foreign key, no unique constraint. Drop the foreign keys first (MySQL
    keeps an index alive while a key uses it), then every single-column index
    on those columns (the ix_* ones and MySQL's implicit FK indexes), then the
    teams unique constraint.
    """
    from app.db import engine

    rev = _align_revision()
    with engine.begin() as conn:
        for spec in rev.FOREIGN_KEYS:
            for fk in inspect(conn).get_foreign_keys(spec.table):
                if rev.fk_present([fk], spec):
                    print(f"drop foreign key {fk['name']} ({spec.label})")
                    conn.execute(text(f"ALTER TABLE `{spec.table}` DROP FOREIGN KEY `{fk['name']}`"))
        for spec in rev.UNIQUES:
            print(f"drop unique {spec.name}")
            conn.execute(text(f"ALTER TABLE `{spec.table}` DROP INDEX `{spec.name}`"))
        columns = {(s.table, s.columns[0]) for s in rev.INDEXES} | {(s.table, s.column) for s in rev.FOREIGN_KEYS}
        for table, column in sorted(columns):
            for idx in inspect(conn).get_indexes(table):
                if idx["column_names"] == [column] and not idx["unique"]:
                    print(f"drop index {table}.{idx['name']}")
                    conn.execute(text(f"ALTER TABLE `{table}` DROP INDEX `{idx['name']}`"))
    with engine.connect() as conn:
        insp = inspect(conn)
        left = [s.label for s in rev.FOREIGN_KEYS if rev.fk_present(insp.get_foreign_keys(s.table), s)]
        left += [s.name for s in rev.INDEXES if not rev.index_missing(insp.get_indexes(s.table), s)]
    if left:
        raise SystemExit(f"drift simulation left these in place: {left}")


ORPHAN_PUB_LEAGUE = "orphan-pub-league"
ORPHAN_EVENT = "Orphan event"
DUPLICATE_TEAM = "Duplicate team"


def add_orphans() -> None:
    """On a drifted database: an event and a league pointing nowhere, and two same-named teams."""
    from app.db import engine

    with engine.begin() as conn:
        league_id = conn.execute(text("SELECT id FROM leagues WHERE slug = 'default'")).scalar_one()
        conn.execute(
            text("INSERT INTO events (league_id, name, event_date, status) VALUES (999999, :n, NOW(), 'published')"),
            {"n": ORPHAN_EVENT},
        )
        conn.execute(
            text("INSERT INTO leagues (name, slug, is_active, pub_id) VALUES ('Orphan pub league', :s, 1, 999999)"),
            {"s": ORPHAN_PUB_LEAGUE},
        )
        for _ in range(2):
            conn.execute(text("INSERT INTO teams (league_id, name) VALUES (:l, :n)"), {"l": league_id, "n": DUPLICATE_TEAM})


def assert_orphans() -> None:
    """events.league_id FK and the teams unique are skipped, leagues.pub_id repaired, the rest added."""
    from app.db import engine

    rev = _align_revision()
    skipped = {"events.league_id -> leagues.id"}
    errors = []
    with engine.connect() as conn:
        insp = inspect(conn)
        for spec in rev.FOREIGN_KEYS:
            present = rev.fk_present(insp.get_foreign_keys(spec.table), spec)
            if present == (spec.label in skipped):
                errors.append(f"foreign key {spec.label}: present={present}")
        for spec in rev.INDEXES:
            if rev.index_missing(insp.get_indexes(spec.table), spec):
                errors.append(f"index {spec.name} missing")
        uq = rev.UNIQUES[0]
        if not rev.unique_missing(insp.get_indexes(uq.table), insp.get_unique_constraints(uq.table), uq):
            errors.append(f"unique {uq.name} was added despite duplicates")
        if conn.execute(text("SELECT COUNT(*) FROM events WHERE name = :n AND league_id = 999999"),
                        {"n": ORPHAN_EVENT}).scalar() != 1:
            errors.append("orphan event was changed or deleted")
        if conn.execute(text("SELECT pub_id FROM leagues WHERE slug = :s"), {"s": ORPHAN_PUB_LEAGUE}).one()[0] is not None:
            errors.append("leagues.pub_id orphan was not set to NULL")
        if conn.execute(text("SELECT COUNT(*) FROM teams WHERE name = :n"), {"n": DUPLICATE_TEAM}).scalar() != 2:
            errors.append("duplicate teams were changed or deleted")
    if errors:
        raise SystemExit("orphan handling wrong:\n  " + "\n  ".join(errors))
    print("orphan handling as expected")


if __name__ == "__main__":
    commands = {
        "create-db": create_db,
        "seed-sample": seed_sample,
        "build-legacy": build_legacy,
        "dump": dump,
        "assert-state": assert_state,
        "simulate-prod-drift": simulate_prod_drift,
        "add-orphans": add_orphans,
        "assert-orphans": assert_orphans,
    }
    if len(sys.argv) < 2 or sys.argv[1] not in commands:
        raise SystemExit(__doc__)
    commands[sys.argv[1]](*sys.argv[2:])
