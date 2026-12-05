#!/usr/bin/env python3
"""Alembic migration path (#218), tested on SQLite files.

The MySQL 8 counterpart runs in CI (.github/workflows/python-tests.yml, job
"migrations-mysql").
"""
import asyncio

import pytest
from sqlalchemy import create_engine, inspect, text

from app import db_init, db_migrations, migrate
from app.models import Base


@pytest.fixture()
def engine(tmp_path, monkeypatch):
    eng = create_engine(f"sqlite:///{tmp_path / 'll.db'}")
    # The frozen legacy helpers inspect app.db's module-level engine.
    monkeypatch.setattr(db_migrations, "engine", eng)
    yield eng
    eng.dispose()


def schema_snapshot(eng):
    """Comparable description of every app table (alembic_version excluded)."""
    insp = inspect(eng)
    snapshot = {}
    for table in sorted(insp.get_table_names()):
        if table == migrate.VERSION_TABLE:
            continue
        snapshot[table] = {
            "columns": [
                (c["name"], str(c["type"]), c["nullable"], str(c.get("default"))) for c in insp.get_columns(table)
            ],
            "pk": insp.get_pk_constraint(table)["constrained_columns"],
            "indexes": sorted((i["name"], tuple(i["column_names"]), bool(i["unique"])) for i in insp.get_indexes(table)),
            "uniques": sorted(tuple(u["column_names"]) for u in insp.get_unique_constraints(table)),
            "fks": sorted(
                (tuple(f["constrained_columns"]), f["referred_table"], tuple(f["referred_columns"]))
                for f in insp.get_foreign_keys(table)
            ),
        }
    return snapshot


def old_way(eng):
    """How main 75ef0c8 built the schema at startup: create_all + legacy migrations."""
    Base.metadata.create_all(bind=eng)
    db_migrations.run_migrations(eng)


def version(eng):
    with eng.connect() as conn:
        return migrate.current_revision(conn)


def test_empty_database_gets_full_schema_and_default_league(engine):
    assert migrate.migrate(engine) == migrate.EMPTY
    assert version(engine) == migrate.head_revision()
    assert set(Base.metadata.tables) <= set(inspect(engine).get_table_names())
    with engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM leagues WHERE slug = 'default'")).scalar() == 1
    assert migrate.schema_drift(engine) == []


def test_migrations_produce_exactly_what_create_all_and_legacy_produced(engine, tmp_path):
    migrate.migrate(engine)
    reference = create_engine(f"sqlite:///{tmp_path / 'reference.db'}")
    old_way(reference)
    assert schema_snapshot(engine) == schema_snapshot(reference)


def test_second_run_is_a_noop(engine):
    migrate.migrate(engine)
    before = schema_snapshot(engine)
    assert migrate.migrate(engine) == migrate.MANAGED
    assert schema_snapshot(engine) == before
    with engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM leagues WHERE slug = 'default'")).scalar() == 1


def test_pre_alembic_database_is_stamped_without_changes(engine):
    old_way(engine)
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO users (username, email) VALUES ('alice', 'alice@example.com')"))
    before = schema_snapshot(engine)
    with engine.connect() as conn:
        assert migrate.database_state(conn) == migrate.LEGACY

    assert migrate.migrate(engine) == migrate.LEGACY
    assert version(engine) == migrate.head_revision()
    assert schema_snapshot(engine) == before
    with engine.connect() as conn:
        assert conn.execute(text("SELECT username FROM users")).scalars().all() == ["alice"]
        assert conn.execute(text("SELECT COUNT(*) FROM leagues WHERE slug = 'default'")).scalar() == 1


def test_pre_alembic_straggler_gets_missing_column_and_table_before_stamp(engine):
    old_way(engine)
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE users DROP COLUMN display_name"))  # added by a legacy migration
        conn.execute(text("DROP TABLE invitation_sends"))  # only ever created by create_all
    migrate.migrate(engine)
    insp = inspect(engine)
    assert "display_name" in [c["name"] for c in insp.get_columns("users")]
    assert "invitation_sends" in insp.get_table_names()
    assert version(engine) == migrate.head_revision()


def test_legacy_catch_up_runs_only_before_the_stamp(engine, monkeypatch):
    old_way(engine)
    calls = []
    monkeypatch.setattr(db_migrations, "run_migrations", lambda eng: calls.append(eng))
    migrate.migrate(engine)
    migrate.migrate(engine)
    assert calls == [engine]


def test_unknown_old_tables_are_left_alone(engine):
    old_way(engine)
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE qr_tickets (id INTEGER PRIMARY KEY, code VARCHAR(50))"))
        conn.execute(text("INSERT INTO qr_tickets (code) VALUES ('X1')"))
    migrate.migrate(engine)
    assert migrate.schema_drift(engine) == []
    with engine.connect() as conn:
        assert conn.execute(text("SELECT code FROM qr_tickets")).scalar() == "X1"


def test_startup_runs_no_ddl_when_alembic_manages_the_database(engine, monkeypatch):
    migrate.migrate(engine)
    monkeypatch.setattr(migrate, "migrate", lambda *a, **k: pytest.fail("startup must not migrate"))
    monkeypatch.setattr(db_migrations, "run_migrations", lambda *a: pytest.fail("startup must not run legacy ALTERs"))
    db_init.ensure_schema(engine)


def test_startup_reports_a_database_behind_head_without_migrating(engine, monkeypatch, caplog):
    migrate.migrate(engine)
    monkeypatch.setattr(migrate, "head_revision", lambda config=None: "9999_future")
    monkeypatch.setattr(migrate, "migrate", lambda *a, **k: pytest.fail("startup must not migrate"))
    db_init.ensure_schema(engine)
    assert "python -m app.migrate" in caplog.text


def test_startup_migrates_a_database_alembic_does_not_manage_yet(engine):
    old_way(engine)
    db_init.ensure_schema(engine)
    assert version(engine) == migrate.head_revision()


def test_init_db_uses_the_schema_check(monkeypatch):
    seen = []
    monkeypatch.setattr(db_init, "ensure_schema", lambda: seen.append("schema"))
    for name in ("backfill_qr_redemptions", "disable_known_demo_passwords", "init_system_settings",
                 "bootstrap_admin", "prepare_admin_oauth"):
        monkeypatch.setattr(db_init, name, lambda: None)
    monkeypatch.setattr(db_init, "demo_seed_enabled", lambda: False)
    asyncio.run(db_init.init_db())
    assert seen == ["schema"]


def test_main_exits_non_zero_when_migration_fails(tmp_path, monkeypatch):
    monkeypatch.setenv("MIGRATE_DB_WAIT_SECONDS", "0")
    unreachable = create_engine(f"sqlite:///{tmp_path / 'missing' / 'dir' / 'x.db'}")
    assert migrate.main(unreachable) == 1


def test_main_exits_zero_on_success(engine, monkeypatch):
    monkeypatch.setenv("MIGRATE_DB_WAIT_SECONDS", "0")
    assert migrate.main(engine) == 0
    assert version(engine) == migrate.head_revision()


def test_alembic_has_a_single_head_starting_at_the_baseline():
    from alembic.script import ScriptDirectory

    script = ScriptDirectory.from_config(migrate.alembic_config())
    assert len(script.get_heads()) == 1
    assert [r.revision for r in script.walk_revisions()][-1] == migrate.BASELINE_REVISION


def test_mysql_blob_size_is_not_reported_as_a_type_change():
    from types import SimpleNamespace

    from sqlalchemy import LargeBinary, String
    from sqlalchemy.dialects.mysql import BLOB, LONGBLOB, MEDIUMBLOB

    mysql = SimpleNamespace(dialect=SimpleNamespace(name="mysql"))
    big = LargeBinary(length=16 * 1024 * 1024)
    assert migrate.compare_type(mysql, None, None, LONGBLOB(), big) is False
    assert migrate.compare_type(mysql, None, None, MEDIUMBLOB(), big) is True
    assert migrate.compare_type(mysql, None, None, BLOB(), LargeBinary()) is False
    assert migrate.compare_type(mysql, None, None, MEDIUMBLOB(), LargeBinary(length=70000)) is False
    assert migrate.compare_type(mysql, None, None, String(10), String(20)) is None
    sqlite = SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))
    assert migrate.compare_type(sqlite, None, None, LONGBLOB(), big) is None


def test_0002_adds_users_language_to_a_database_at_the_baseline(engine):
    from alembic import command

    config = migrate.alembic_config()
    migrate._run(engine, config, command.upgrade, migrate.BASELINE_REVISION)
    assert "language" not in [c["name"] for c in inspect(engine).get_columns("users")]
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO users (username, email) VALUES ('alice', 'alice@example.com')"))

    assert migrate.migrate(engine) == migrate.MANAGED
    assert version(engine) == migrate.head_revision()
    column = next(c for c in inspect(engine).get_columns("users") if c["name"] == "language")
    assert column["nullable"] is True
    with engine.connect() as conn:
        assert conn.execute(text("SELECT username, language FROM users")).one() == ("alice", None)
    assert migrate.schema_drift(engine) == []
