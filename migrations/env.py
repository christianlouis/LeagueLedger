"""Alembic environment for LeagueLedger.

The database URL comes from the same environment variables as app/db.py
(DATABASE_URL, or DB_DRIVER with DB_HOST, DB_PORT, DB_NAME, DB_USER, DB_PASS). ``app.migrate`` hands in an open
connection via ``config.attributes["connection"]``; the alembic CLI builds its
own engine from that URL (or from ``sqlalchemy.url`` / ``-x dburl=...`` if set,
which the tests use for SQLite).
"""
from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

from app.migrate import compare_type, include_object  # include_object: see its docstring
from app.models import Base

config = context.config

if config.config_file_name is not None and config.attributes.get("configure_logger", True):
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def database_url() -> str:
    url = context.get_x_argument(as_dictionary=True).get("dburl") or config.get_main_option("sqlalchemy.url")
    if url:
        return url
    from app.db import SQLALCHEMY_DATABASE_URL

    return SQLALCHEMY_DATABASE_URL


def _configure(**kwargs):
    context.configure(
        target_metadata=target_metadata,
        include_object=include_object,
        compare_type=compare_type,
        render_as_batch=True,  # SQLite needs batch mode for ALTERs; harmless on MySQL
        **kwargs,
    )


def run_migrations_offline() -> None:
    _configure(url=database_url(), literal_binds=True, dialect_opts={"paramstyle": "named"})
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connection = config.attributes.get("connection")
    if connection is not None:
        _configure(connection=connection)
        with context.begin_transaction():
            context.run_migrations()
        return

    engine = create_engine(database_url(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        _configure(connection=connection)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
