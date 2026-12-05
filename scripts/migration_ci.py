#!/usr/bin/env python3
"""Helpers for the MySQL migration job in CI (.github/workflows/python-tests.yml).

    python scripts/migration_ci.py create-db NAME   # CREATE DATABASE (needs a privileged DB_USER)
    python scripts/migration_ci.py build-legacy     # schema the pre-Alembic way: create_all + legacy migrations
    python scripts/migration_ci.py dump FILE        # SHOW CREATE TABLE of every table except alembic_version
    python scripts/migration_ci.py assert-state STATE   # managed / legacy / empty

The database comes from the usual DB_* environment variables (see app/db.py).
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
    url = f"mysql+pymysql://{db.DB_USER}:{db.DB_PASS}@{db.DB_HOST}:{db.DB_PORT}/"
    with create_engine(url).connect() as conn:
        conn.execute(text(f"CREATE DATABASE IF NOT EXISTS `{name}`"))


def build_legacy() -> None:
    from app.db import engine
    from app.db_migrations import run_migrations
    from app.models import Base

    Base.metadata.create_all(bind=engine)
    run_migrations(engine)


def normalise(ddl: str) -> str:
    """Sort the index lines of a CREATE TABLE; columns and constraints keep their order.

    create_all creates a table's indexes in set order (differs between runs),
    and MySQL lists them in creation order. That order carries no meaning.
    """
    first, *body, last = ddl.split("\n")
    body = [line.rstrip(",") for line in body]
    is_index = [line.lstrip().startswith(("KEY ", "UNIQUE KEY ", "FULLTEXT KEY ")) for line in body]
    indexes = iter(sorted(line for line, idx in zip(body, is_index, strict=True) if idx))
    body = [next(indexes) if idx else line for line, idx in zip(body, is_index, strict=True)]
    return "\n".join([first, *body, last])


def dump(path: str) -> None:
    from app.db import engine

    lines = []
    with engine.connect() as conn:
        for table in sorted(inspect(conn).get_table_names()):
            if table == "alembic_version":
                continue
            ddl = conn.execute(text(f"SHOW CREATE TABLE `{table}`")).one()[1]
            lines.append(normalise(re.sub(r" AUTO_INCREMENT=\d+", "", ddl)) + ";\n")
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


if __name__ == "__main__":
    commands = {"create-db": create_db, "build-legacy": build_legacy, "dump": dump, "assert-state": assert_state}
    if len(sys.argv) < 2 or sys.argv[1] not in commands:
        raise SystemExit(__doc__)
    commands[sys.argv[1]](*sys.argv[2:])
