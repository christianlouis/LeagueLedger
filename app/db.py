#!/usr/bin/env python3
"""Database engine and session factory.

The database is configured from the environment (issue #183):

* ``DATABASE_URL``: a complete SQLAlchemy/libpq URL. Wins over everything
  else. ``postgres://`` and ``postgresql://`` (as CloudNativePG writes them into
  its ``<cluster>-app`` secret, key ``uri``) are mapped to the psycopg 3 driver,
  ``mysql://`` to PyMySQL.
* otherwise ``DB_DRIVER`` (``mysql``, the default, or ``postgresql``) together
  with ``DB_HOST``, ``DB_PORT`` (default 3306 / 5432), ``DB_NAME``, ``DB_USER``,
  ``DB_PASS``. ``DB_USER`` and ``DB_PASS`` are percent-decoded, exactly as
  before #183, when they were pasted into a ``mysql+pymysql://`` URL string
  that SQLAlchemy's ``make_url`` decoded: an existing ``DB_PASS=p%40ss``
  still means ``p@ss``. Any other character (``@``, ``:``, ``/``, ``#``) needs
  no escaping. The same rule applies to ``DB_DRIVER=postgresql``; for
  PostgreSQL ``DATABASE_URL`` (CNPG's ``uri`` key) is the preferred way.

At startup the app logs which backend it uses (:func:`describe`): dialect,
host, port and database name, never the user or the password.

A ``.env`` file in the project root (python-dotenv searches upwards from this
file) is loaded when this module is imported; real environment variables win
over it.
"""
import logging
import os
from urllib.parse import unquote

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.engine import URL, make_url
from sqlalchemy.orm import sessionmaker

logger = logging.getLogger(__name__)

# A local ``.env`` has to be read before the URL below is built. Every entry
# point (the app, ``python -m app.migrate``, the tools) imports this module
# first, so this is the one place that covers them all (#299). Variables that
# are already set in the environment win, as before.
load_dotenv()

DRIVERS = {
    "mysql": ("mysql+pymysql", "3306"),
    "postgresql": ("postgresql+psycopg", "5432"),
}
DRIVER_ALIASES = {
    "mysql": "mysql", "mariadb": "mysql", "mysql+pymysql": "mysql",
    "postgresql": "postgresql", "postgres": "postgresql", "pg": "postgresql",
    "postgresql+psycopg": "postgresql",
}
# Scheme given in DATABASE_URL -> driver the app ships with.
URL_SCHEMES = {
    "postgres": "postgresql+psycopg",
    "postgresql": "postgresql+psycopg",
    "mysql": "mysql+pymysql",
}


def normalize_url(raw: str) -> URL:
    """Parse a database URL and pin the drivers this app installs (psycopg 3, PyMySQL)."""
    raw = raw.strip()
    scheme, sep, rest = raw.partition("://")
    if sep and scheme in URL_SCHEMES:
        raw = f"{URL_SCHEMES[scheme]}://{rest}"
    return make_url(raw)


def database_driver(env=None) -> str:
    env = os.environ if env is None else env
    name = (env.get("DB_DRIVER") or "mysql").strip().lower()
    if name not in DRIVER_ALIASES:
        raise ValueError(f"Unsupported DB_DRIVER {name!r}; use 'mysql' or 'postgresql'")
    return DRIVER_ALIASES[name]


def database_url(env=None) -> URL:
    """The database URL from the environment (see module docstring)."""
    env = os.environ if env is None else env
    if (env.get("DATABASE_URL") or "").strip():
        return normalize_url(env["DATABASE_URL"])
    drivername, default_port = DRIVERS[database_driver(env)]
    # Percent-decoded like the f-string URL of the releases before #183 (see
    # module docstring), so an existing escaped DB_PASS keeps working.
    password = env.get("DB_PASS", "pubquiz_pass")
    return URL.create(
        drivername,
        username=unquote(env.get("DB_USER", "pubquiz_user")),
        password=unquote(password) if password else None,
        host=env.get("DB_HOST", "localhost"),
        port=int(env.get("DB_PORT") or default_port),
        database=env.get("DB_NAME", "pubquiz_db"),
    )


def describe(url: URL) -> str:
    """Backend for the startup log: dialect, host, port, database. Never user or password."""
    port = f":{url.port}" if url.port else ""
    return f"{url.get_backend_name()} on {url.host or 'local'}{port}, database {url.database or '-'}"


# A URL object, not a string: str(URL) masks the password.
SQLALCHEMY_DATABASE_URL = database_url()

# Create engine with appropriate parameters
engine = create_engine(
    SQLALCHEMY_DATABASE_URL,
    pool_pre_ping=True,
    pool_recycle=3600,
    # Keep bound values (e-mails, hashes, tokens) out of error messages/Sentry.
    hide_parameters=True,
)

# Create session factory
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

# Import Base from models to ensure we use the same instance (re-exported)
from .models import Base  # noqa: E402, F401  (must follow engine setup)

# Schema changes are made by Alembic only (migrations/, run via
# `python -m app.migrate`, issue #218). The ad-hoc ALTERs that used to live
# here were never called anymore and have been removed.

# Add the missing get_db function
def get_db():
    """Database dependency for FastAPI endpoints"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
