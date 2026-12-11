"""pytest plugin: run SQLite-based unit tests against PostgreSQL (#183, CI job migrations-postgres).

    LL_TEST_POSTGRES_URL=postgresql://postgres@127.0.0.1:5432/postgres \\
        PYTHONPATH=tests python -m pytest -p pg_smoke_plugin tests/unit/views

Every ``create_engine("sqlite...")`` made by a test gets a fresh, empty
PostgreSQL database instead (SQLite-only connect arguments and pools are
dropped, ``PRAGMA`` statements become no-ops, also on the raw DBAPI connection). The tests then create their
tables with ``create_all`` as usual, so the app's queries run on PostgreSQL.
After each test its engines are disposed and their databases dropped, so
the server's connection limit is never reached.
"""
import itertools
import os

import psycopg
import pytest
import sqlalchemy
from sqlalchemy import event

_create_engine = sqlalchemy.create_engine
_counter = itertools.count()
_admin = None
_open = []  # (engine, database name) created during the running test


def _server_url():
    from app.db import normalize_url

    return normalize_url(os.environ["LL_TEST_POSTGRES_URL"])


def _is_pragma(statement) -> bool:
    return isinstance(statement, str) and statement.lstrip().upper().startswith("PRAGMA")


class _Connection(psycopg.Connection):
    """Tests enable SQLite foreign keys on the raw connection; PostgreSQL has them anyway."""

    def execute(self, query, *args, **kwargs):
        return super().execute("SELECT 1" if _is_pragma(query) else query, *args, **kwargs)


def _postgres_engine(*args, **kwargs):
    global _admin
    server = _server_url()
    if _admin is None:
        _admin = _create_engine(server, isolation_level="AUTOCOMMIT")
    name = f"smoke_{os.getpid()}_{next(_counter)}"
    with _admin.connect() as conn:
        conn.exec_driver_sql(f'CREATE DATABASE "{name}"')
    kwargs.pop("connect_args", None)
    kwargs.pop("poolclass", None)
    url = server.set(database=name)
    conninfo = url.set(drivername="postgresql").render_as_string(hide_password=False)
    engine = _create_engine(url, *args, creator=lambda: _Connection.connect(conninfo), **kwargs)
    _open.append((engine, name))

    @event.listens_for(engine, "before_cursor_execute", retval=True)
    def _skip_pragma(conn, cursor, statement, parameters, context, executemany):
        if _is_pragma(statement):
            return "SELECT 1", ()
        return statement, parameters

    return engine


def create_engine(url, *args, **kwargs):
    text = str(url)
    # A path that must not exist (tests for unreachable databases) stays SQLite.
    if text.startswith("sqlite") and "missing" not in text and "nonexistent" not in text:
        return _postgres_engine(*args, **kwargs)
    return _create_engine(url, *args, **kwargs)


if os.environ.get("LL_TEST_POSTGRES_URL"):
    sqlalchemy.create_engine = create_engine


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_teardown(item, nextitem):
    """After the test's fixtures are finalised: release its databases."""
    yield
    while _open:
        engine, name = _open.pop()
        engine.dispose()
        with _admin.connect() as conn:
            conn.exec_driver_sql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
