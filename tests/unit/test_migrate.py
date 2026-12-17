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
    monkeypatch.setattr(db_init, "engine", create_engine("sqlite://"))  # the data steps' lock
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


# --- 0003_align_legacy_schema ---------------------------------------------------

def align_revision():
    from alembic.script import ScriptDirectory

    return ScriptDirectory.from_config(migrate.alembic_config()).get_revision("0003_align_legacy_schema").module


def test_0003_specs_match_the_models():
    """The indexes, unique constraint and FKs 0003 adds are exactly what app.models declares."""
    rev = align_revision()
    tables = Base.metadata.tables
    for spec in rev.INDEXES:
        index = next(i for i in tables[spec.table].indexes if i.name == spec.name)
        assert tuple(c.name for c in index.columns) == spec.columns and not index.unique
    for spec in rev.UNIQUES:
        uq = next(c for c in tables[spec.table].constraints if getattr(c, "name", None) == spec.name)
        assert tuple(c.name for c in uq.columns) == spec.columns
    for spec in rev.FOREIGN_KEYS:
        fk = next(f for f in tables[spec.table].foreign_keys if f.parent.name == spec.column)
        assert (fk.column.table.name, fk.column.name) == (spec.referred_table, spec.referred_column)
        assert fk.ondelete == spec.ondelete


def test_0003_decisions():
    rev = align_revision()
    fk = rev.ForeignKeySpec("events", "league_id", "leagues")
    pub = rev.ForeignKeySpec("leagues", "pub_id", "pubs", ondelete="SET NULL")
    reflected = {"name": "events_ibfk_7", "constrained_columns": ["league_id"],
                 "referred_table": "leagues", "referred_columns": ["id"]}
    assert rev.fk_present([reflected], fk)  # any name
    assert not rev.fk_present([{**reflected, "referred_table": "users"}], fk)
    assert not rev.fk_present([{**reflected, "constrained_columns": ["quizmaster_id"]}], fk)
    assert not rev.fk_present([], fk)

    assert rev.fk_plan(fk, 0) == rev.CREATE
    assert rev.fk_plan(fk, 3) == rev.SKIP_ORPHANS
    assert rev.fk_plan(pub, 0) == rev.CREATE
    assert rev.fk_plan(pub, 3) == rev.NULL_ORPHANS_THEN_CREATE

    idx = rev.IndexSpec("teams", "ix_teams_league_id", ("league_id",))
    assert rev.index_missing([{"name": "other", "column_names": ["league_id"]}], idx)
    assert not rev.index_missing([{"name": "ix_teams_league_id", "column_names": ["league_id"]}], idx)
    composite = [{"name": "_league_team_name_uc", "column_names": ["league_id", "name"], "unique": True}]
    assert rev.has_leading_index(composite, "league_id")
    assert not rev.has_leading_index(composite, "name")

    uq = rev.UNIQUES[0]
    assert rev.unique_missing([], [], uq)
    assert not rev.unique_missing(composite, [], uq)
    assert not rev.unique_missing([], [{"name": "_league_team_name_uc"}], uq)
    assert rev.unique_missing([{**composite[0], "unique": False}], [], uq)


class RecordingOps:
    """Stands in for Alembic's op: creates indexes, records constraint DDL (SQLite can't ALTER those)."""

    def __init__(self, conn):
        self.conn = conn
        self.calls = []

    def create_index(self, name, table, columns, unique=False):
        self.conn.execute(text(f"CREATE INDEX {name} ON {table} ({', '.join(columns)})"))
        self.calls.append(("index", name, table, tuple(columns)))

    def create_unique_constraint(self, name, table, columns):
        self.calls.append(("unique", name, table, tuple(columns)))

    def create_foreign_key(self, name, table, referred_table, columns, referred_columns, ondelete=None):
        self.calls.append(("fk", name, table, tuple(columns), referred_table, ondelete))


LEGACY_DDL = (
    # Production-like: these columns came from ALTER TABLE ADD COLUMN, without index/FK/unique.
    "CREATE TABLE users (id INTEGER PRIMARY KEY, username VARCHAR(50))",
    "CREATE TABLE pubs (id INTEGER PRIMARY KEY)",
    "CREATE TABLE pub_groups (id INTEGER PRIMARY KEY)",
    "CREATE TABLE leagues (id INTEGER PRIMARY KEY, name VARCHAR(100), pub_id INTEGER, pub_group_id INTEGER)",
    "CREATE TABLE events (id INTEGER PRIMARY KEY, league_id INTEGER, quizmaster_id INTEGER)",
    "CREATE TABLE league_quizmasters (id INTEGER PRIMARY KEY, league_id INTEGER, created_by INTEGER)",
    "CREATE TABLE qr_codes (id INTEGER PRIMARY KEY, league_id INTEGER)",
    "CREATE TABLE qr_sets (id INTEGER PRIMARY KEY, league_id INTEGER)",
    "CREATE TABLE teams (id INTEGER PRIMARY KEY, league_id INTEGER, name VARCHAR(100))",
)


def legacy_tables(eng, *rows):
    with eng.begin() as conn:
        for sql in LEGACY_DDL + rows:
            conn.execute(text(sql))


def test_0003_adds_everything_missing_when_data_is_clean(engine):
    rev = align_revision()
    legacy_tables(
        engine,
        "INSERT INTO users (id) VALUES (1)",
        "INSERT INTO pubs (id) VALUES (1)",
        "INSERT INTO leagues (id, name, pub_id) VALUES (1, 'L', 1)",
        "INSERT INTO events (id, league_id, quizmaster_id) VALUES (1, 1, NULL)",
        "INSERT INTO teams (id, league_id, name) VALUES (1, 1, 'A'), (2, 1, 'B'), (3, NULL, 'A'), (4, NULL, 'A')",
    )
    with engine.begin() as conn:
        ops = RecordingOps(conn)
        done = rev.align(conn, ops, can_alter_constraints=True)
    assert done["skipped"] == [] and done["nulled"] == {}
    assert {c[1] for c in ops.calls if c[0] == "index"} == {s.name for s in rev.INDEXES} | {
        "quizmaster_id", "created_by"  # FK columns without a model index: MySQL's implicit name
    }
    assert [c[1] for c in ops.calls if c[0] == "unique"] == ["_league_team_name_uc"]
    fks = [c for c in ops.calls if c[0] == "fk"]
    assert len(fks) == len(rev.FOREIGN_KEYS)
    assert all(c[1] is None for c in fks)  # MySQL names them <table>_ibfk_N, like the baseline
    assert ("fk", None, "leagues", ("pub_id",), "pubs", "SET NULL") in fks
    # MySQL needs the index before the foreign key
    order = [(c[0], c[2], c[3]) for c in ops.calls]
    assert order.index(("index", "events", ("quizmaster_id",))) < order.index(("fk", "events", ("quizmaster_id",)))


def test_0003_orphans_are_nulled_only_for_set_null_keys_and_duplicates_skip_the_unique(engine, caplog):
    rev = align_revision()
    legacy_tables(
        engine,
        "INSERT INTO users (id) VALUES (1)",
        "INSERT INTO leagues (id, name, pub_id, pub_group_id) VALUES (1, 'L', 42, NULL), (2, 'M', NULL, 7)",
        "INSERT INTO events (id, league_id, quizmaster_id) VALUES (1, 1, 1), (2, 99, 1), (3, 98, 5), (4, NULL, NULL)",
        "INSERT INTO league_quizmasters (id, league_id, created_by) VALUES (1, 1, 77)",
        "INSERT INTO teams (id, league_id, name) VALUES (1, 1, 'A'), (2, 1, 'A'), (3, 2, 'A')",
    )
    with caplog.at_level("WARNING", logger="app.migrate"), engine.begin() as conn:
        ops = RecordingOps(conn)
        done = rev.align(conn, ops, can_alter_constraints=True)

    assert set(done["skipped"]) == {
        "_league_team_name_uc",
        "events.league_id -> leagues.id",
        "events.quizmaster_id -> users.id",
        "league_quizmasters.created_by -> users.id",
    }
    assert done["nulled"] == {"leagues.pub_id -> pubs.id": 1, "leagues.pub_group_id -> pub_groups.id": 1}
    created = {(c[2], c[3]) for c in ops.calls if c[0] == "fk"}
    assert ("leagues", ("pub_id",)) in created and ("teams", ("league_id",)) in created
    assert ("events", ("league_id",)) not in created
    assert not [c for c in ops.calls if c[0] == "unique"]

    with engine.connect() as conn:
        # SET NULL keys repaired, nothing else touched or deleted
        assert conn.execute(text("SELECT pub_id, pub_group_id FROM leagues ORDER BY id")).all() == [
            (None, None), (None, None)
        ]
        assert conn.execute(text("SELECT league_id, quizmaster_id FROM events ORDER BY id")).all() == [
            (1, 1), (99, 1), (98, 5), (None, None)
        ]
        assert conn.execute(text("SELECT created_by FROM league_quizmasters")).scalar() == 77
        assert conn.execute(text("SELECT COUNT(*) FROM teams")).scalar() == 3

    messages = "\n".join(r.getMessage() for r in caplog.records)
    assert "Not adding foreign key events.league_id -> leagues.id: 2 row(s)" in messages
    assert "[98, 99]" in messages
    assert "Not adding unique constraint _league_team_name_uc" in messages
    assert "league_id=1, name='A' (2x)" in messages


def test_0003_without_alter_support_only_creates_indexes(engine):
    rev = align_revision()
    legacy_tables(engine)
    with engine.begin() as conn:
        ops = RecordingOps(conn)
        rev.align(conn, ops, can_alter_constraints=False)
    assert {c[0] for c in ops.calls} == {"index"}


WINNER_CARD_COLUMNS = {"prize", "bound_team_id", "join_by_request"}
WINNER_CARD_INDEX = "ix_qr_codes_event_id"


def strip_winner_cards(snapshot):
    """Remove what 0010 (winner cards) adds to qr_codes; checked in its own test."""
    table = snapshot["qr_codes"]
    table["columns"] = [column for column in table["columns"] if column[0] not in WINNER_CARD_COLUMNS]
    table["uniques"] = [unique for unique in table["uniques"] if not set(unique) & WINNER_CARD_COLUMNS]
    table["fks"] = [fk for fk in table["fks"] if not set(fk[0]) & WINNER_CARD_COLUMNS]
    table["indexes"] = [index for index in table["indexes"] if index[0] != WINNER_CARD_INDEX]
    return snapshot


def without_winner_cards(drift):
    """Drift minus the qr_codes columns, foreign key and constraint of 0010."""
    def later(d):
        if d[0] == "add_column":
            return d[2] == "qr_codes" and d[3].name in WINNER_CARD_COLUMNS
        if d[0] in ("add_fk", "add_constraint"):
            return d[1].table.name == "qr_codes" and set(d[1].columns.keys()) & WINNER_CARD_COLUMNS
        if d[0] == "add_index":
            return d[1].name == WINNER_CARD_INDEX
        return False

    return [d for d in drift if not later(d)]


NIGHT_MAIL_COLUMNS = {"night_mail_opt_in", "night_mail_opt_in_at", "night_mail_opt_in_source",
                      "night_mail_opt_in_version"}


def strip_night_mail(snapshot):
    """Remove what 0013 (night mail) adds; checked in its own test."""
    snapshot.pop("night_mail_deliveries", None)
    table = snapshot["users"]
    table["columns"] = [column for column in table["columns"] if column[0] not in NIGHT_MAIL_COLUMNS]
    return snapshot


def without_night_mail(drift):
    """Drift minus the users columns and the delivery table of 0013."""
    def later(d):
        if d[0] == "add_column":
            return d[2] == "users" and d[3].name in NIGHT_MAIL_COLUMNS
        if d[0] == "add_table":
            return d[1].name == "night_mail_deliveries"
        if d[0] == "add_index":
            return d[1].table.name == "night_mail_deliveries"
        return False

    return [d for d in drift if not later(d)]


def test_0003_restores_dropped_indexes_on_sqlite_and_is_a_noop_on_a_fresh_database(engine):
    from alembic import command

    config = migrate.alembic_config()
    migrate._run(engine, config, command.upgrade, "0002_user_language")
    before = schema_snapshot(engine)
    with engine.begin() as conn:
        for name in ("ix_events_league_id", "ix_leagues_pub_id", "ix_teams_league_id"):
            conn.execute(text(f"DROP INDEX {name}"))
    assert migrate.migrate(engine) == migrate.MANAGED
    assert version(engine) == migrate.head_revision()
    after = schema_snapshot(engine)
    # 0007 (ranks, guest list, question sets) only appends nullable columns; checked in its own test.
    for table, added in {"leagues": {"rank_tiers", "guest_min_nights"}, "events": {"quiz_set"},
                         "event_results": {"sheet_codes"}}.items():
        after[table]["columns"] = [column for column in after[table]["columns"] if column[0] not in added]
    # 0004 (link invitations), 0005 (pub showcase), 0006 (pub news), 0008 (table booking)
    # and 0009 (league change log) change their tables on top; checked in own tests.
    later = {"invitations", "pubs", "pub_news", "pub_tables", "table_bookings", "league_changes", "admin_audit",
                 "wallet_passes", "wallet_devices", "api_keys", *MCP_OAUTH_TABLES,
                 *PUB_WEBHOOK_TABLES, *PUSH_TABLES, *SIGNUP_TABLES, *MOBILE_TABLES, *SHEET_TABLES}
    strip_winner_cards(after)
    strip_night_mail(after)
    strip_white_label(after)
    assert {k: v for k, v in after.items() if k not in later} == \
        {k: v for k, v in before.items() if k not in later}
    assert migrate.schema_drift(engine) == []


# --- 0004_invitation_links -------------------------------------------------------

def test_0004_makes_invitation_email_optional_and_adds_label(engine):
    from alembic import command

    config = migrate.alembic_config()
    migrate._run(engine, config, command.upgrade, "0003_align_legacy_schema")
    columns = {c["name"]: c for c in inspect(engine).get_columns("invitations")}
    assert columns["email"]["nullable"] is False and "label" not in columns
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO users (id, username, email) VALUES (1, 'admin', 'admin@example.com')"))
        conn.execute(text(
            "INSERT INTO invitations (email, role, token_hash, invited_by, created_at, last_sent_at, send_count, "
            "expires_at, can_edit_all_nights, can_merge_teams) VALUES ('neil@example.com', 'quizmaster', 'abc', 1, "
            "'2026-12-05', '2026-12-05', 1, '2026-12-19', 0, 0)"))

    assert migrate.migrate(engine) == migrate.MANAGED
    columns = {c["name"]: c for c in inspect(engine).get_columns("invitations")}
    assert columns["email"]["nullable"] is True and columns["label"]["nullable"] is True
    with engine.connect() as conn:
        assert conn.execute(text("SELECT email, label FROM invitations")).one() == ("neil@example.com", None)
    assert migrate.schema_drift(engine) == []


# --- 0005_pub_showcase -------------------------------------------------------------

def test_0005_adds_pub_showcase_columns_and_unique_domain(engine):
    from alembic import command

    config = migrate.alembic_config()
    migrate._run(engine, config, command.upgrade, "0004_invitation_links")
    assert "custom_domain" not in {c["name"] for c in inspect(engine).get_columns("pubs")}
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO pubs (id, name, slug, is_active) VALUES (1, 'Irish Rover', 'irish-rover', 1)"))

    assert migrate.migrate(engine) == migrate.MANAGED
    columns = {c["name"] for c in inspect(engine).get_columns("pubs")}
    assert {"tagline", "description", "address", "instagram_url", "facebook_url", "feed_posts",
            "show_facebook_page", "hashtags", "custom_domain", "custom_domain_verified"} <= columns
    assert ("custom_domain",) in {tuple(u["column_names"]) for u in inspect(engine).get_unique_constraints("pubs")}
    with engine.connect() as conn:
        assert conn.execute(text("SELECT show_facebook_page, custom_domain, custom_domain_verified FROM pubs")).one() == (0, None, 0)
    assert migrate.schema_drift(engine) == []


# --- 0006_pub_news -----------------------------------------------------------------

def test_0006_adds_pub_news_and_instagram_profile_flag(engine):
    from alembic import command

    config = migrate.alembic_config()
    migrate._run(engine, config, command.upgrade, "0005_pub_showcase")
    assert not inspect(engine).has_table("pub_news")
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO pubs (id, name, slug, is_active) VALUES (1, 'Irish Rover', 'irish-rover', 1)"))

    assert migrate.migrate(engine) == migrate.MANAGED
    assert inspect(engine).has_table("pub_news")
    with engine.connect() as conn:
        assert conn.execute(text("SELECT show_instagram_profile FROM pubs")).scalar_one() == 0
    assert migrate.schema_drift(engine) == []


# --- 0007_ranks_guests_quiz_sets ------------------------------------------------

def test_0007_adds_rank_guest_and_quiz_set_columns_and_downgrades(engine):
    from alembic import command

    config = migrate.alembic_config()
    migrate._run(engine, config, command.upgrade, "0006_pub_news")
    assert "rank_tiers" not in {c["name"] for c in inspect(engine).get_columns("leagues")}
    migrate._run(engine, config, command.upgrade, "0007_ranks_guests_quiz_sets")
    insp = inspect(engine)
    assert {"rank_tiers", "guest_min_nights"} <= {c["name"] for c in insp.get_columns("leagues")}
    assert "quiz_set" in {c["name"] for c in insp.get_columns("events")}
    migrate._run(engine, config, command.downgrade, "0006_pub_news")
    insp = inspect(engine)
    assert "guest_min_nights" not in {c["name"] for c in insp.get_columns("leagues")}
    assert "quiz_set" not in {c["name"] for c in insp.get_columns("events")}


# --- 0008_table_booking ---------------------------------------------------------

PUB_PLAN_COLUMNS = {"plan", "plan_status", "subscription_ref", "entitlement_issued_at", "entitlement_event_id"}


def without_pub_plan(drift):
    """Drift minus the pubs columns and index of 0012."""
    def later(d):
        if d[0] == "add_column":
            return d[2] == "pubs" and d[3].name in PUB_PLAN_COLUMNS
        if d[0] == "add_index":
            return d[1].name == "ix_pubs_subscription_ref"
        return False

    return [d for d in drift if not later(d)]


def without_later_tables(drift, tables):
    """Drift minus the tables that later revisions add."""
    def later(d):
        return (d[0] == "add_table" and d[1].name in tables) or (d[0] == "add_index" and d[1].table.name in tables)

    return [d for d in drift if not later(d)]


MCP_OAUTH_TABLES = {"mcp_oauth_clients", "mcp_oauth_codes", "mcp_oauth_grants"}
# 0019 (outbound pub webhooks) adds these on top; checked in its own test.
PUB_WEBHOOK_TABLES = {"pub_webhooks", "webhook_deliveries"}
# 0021 (Web Push, #279) adds these on top; checked in its own test.
PUSH_TABLES = {"push_subscriptions", "push_deliveries"}


def without_admin_audit(drift):
    """Drift minus the admin_audit table of 0014 and the tables of later revisions (0016-0019) and the pub lead language of 0020."""
    return without_lead_language(without_later_tables(drift, {"admin_audit"} | WALLET_TABLES | API_KEY_TABLES | MCP_OAUTH_TABLES | PUB_WEBHOOK_TABLES))


WALLET_TABLES = {"wallet_passes", "wallet_devices"}
API_KEY_TABLES = {"api_keys"}  # 0017


def without_lead_language(drift):
    """Drift minus the pubs.lead_language column of 0020, the push tables of 0021 and the white label of 0022."""
    drift = without_white_label(without_later_tables(drift, PUSH_TABLES))
    return [d for d in drift if not (d[0] == "add_column" and d[2] == "pubs" and d[3].name == "lead_language")]


# 0022 (white label) adds these on top; checked in its own test.
WHITE_LABEL_PUB_COLUMNS = {"app_name", "theme_primary", "theme_accent", "theme_paper", "theme_font", "is_demo"}


def without_white_label(drift):
    """Drift minus the pub theme columns and users.home_pub_id (+ its foreign key) of 0022."""
    def later(d):
        if d[0] == "add_column":
            return ((d[2] == "pubs" and d[3].name in WHITE_LABEL_PUB_COLUMNS)
                    or (d[2] == "users" and d[3].name == "home_pub_id"))
        if d[0] == "add_fk":
            return d[1].name == "fk_users_home_pub_id"
        return False

    return without_signups([d for d in drift if not later(d)])


# 0023 (night sign-ups + wallet news) adds these on top; checked in its own test.
SIGNUP_TABLES = {"team_night_signups", "wallet_news"}
# 0024 (native app) adds these on top; checked in its own test.
MOBILE_TABLES = {"mobile_devices", "mobile_login_codes"}


def without_signups(drift):
    """Drift minus the tables of 0023/0024 and wallet_passes.news_key."""
    drift = without_later_tables(without_later_tables(drift, SIGNUP_TABLES), MOBILE_TABLES)
    return without_sheet_checkins([d for d in drift
                                   if not (d[0] == "add_column" and d[2] == "wallet_passes" and d[3].name == "news_key")])


# 0025 (team card check-in) adds these on top; checked in its own test.
SHEET_TABLES = {"sheet_checkins"}


def without_sheet_checkins(drift):
    """Drift minus the sheet_checkins table and event_results.sheet_codes of 0025."""
    return without_pub_qr([d for d in without_later_tables(drift, SHEET_TABLES)
                           if not (d[0] == "add_column" and d[2] == "event_results" and d[3].name == "sheet_codes")])


def without_pub_qr(drift):
    """Drift minus pubs.qr_enabled of 0026."""
    return [d for d in drift if not (d[0] == "add_column" and d[2] == "pubs" and d[3].name == "qr_enabled")]


def strip_white_label(snapshot):
    table = snapshot["users"]
    table["columns"] = [column for column in table["columns"] if column[0] != "home_pub_id"]
    table["fks"] = [fk for fk in table["fks"] if fk[0] != ("home_pub_id",)]
    return snapshot


def test_0008_adds_booking_columns_and_tables_and_downgrades(engine):
    from alembic import command

    config = migrate.alembic_config()
    migrate._run(engine, config, command.upgrade, "0007_ranks_guests_quiz_sets")
    assert "pub_tables" not in inspect(engine).get_table_names()
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO pubs (id, name, slug, is_active) VALUES (1, 'Irish Rover', 'irish-rover', 1)"))
    migrate._run(engine, config, command.upgrade, "0008_table_booking")
    insp = inspect(engine)
    assert {"pub_tables", "table_bookings"} <= set(insp.get_table_names())
    with engine.connect() as conn:
        assert conn.execute(text("SELECT booking_mode FROM pubs")).scalar() == "none"
    migrate._run(engine, config, command.downgrade, "0007_ranks_guests_quiz_sets")
    insp = inspect(engine)
    assert "table_bookings" not in insp.get_table_names()
    assert "booking_mode" not in {c["name"] for c in insp.get_columns("pubs")}


# --- 0009_pub_seat_plan_image ---------------------------------------------------

def test_0009_adds_seat_plan_picture_and_downgrades(engine):
    from alembic import command

    config = migrate.alembic_config()
    migrate._run(engine, config, command.upgrade, "0008_table_booking")
    assert "seat_plan_image" not in {c["name"] for c in inspect(engine).get_columns("pubs")}
    migrate._run(engine, config, command.upgrade, "0009_pub_seat_plan_image")
    columns = {c["name"] for c in inspect(engine).get_columns("pubs")}
    assert {"seat_plan_image", "seat_plan_image_type", "seat_plan_image_updated"} <= columns
    assert without_lead_language(without_night_mail(without_pub_plan(without_winner_cards(
        without_later_tables(migrate.schema_drift(engine), {"league_changes", "admin_audit",
                 "wallet_passes", "wallet_devices", "api_keys", *MCP_OAUTH_TABLES, *PUB_WEBHOOK_TABLES}))))) == []
    migrate._run(engine, config, command.downgrade, "0008_table_booking")
    assert "seat_plan_image" not in {c["name"] for c in inspect(engine).get_columns("pubs")}


# --- 0010_league_changes --------------------------------------------------------

def test_0010_adds_league_changes_and_downgrades(engine):
    from alembic import command

    config = migrate.alembic_config()
    migrate._run(engine, config, command.upgrade, "0009_pub_seat_plan_image")
    assert "league_changes" not in inspect(engine).get_table_names()
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO leagues (name, slug, is_active) VALUES ('Rover', 'rover', 1)"))
    migrate._run(engine, config, command.upgrade, "0010_league_changes")
    insp = inspect(engine)
    assert "league_changes" in insp.get_table_names()
    # Existing leagues keep their scoring: placement_points stays NULL (= default table).
    with engine.connect() as conn:
        assert conn.execute(text("SELECT placement_points FROM leagues WHERE slug = 'rover'")).scalar() is None
    assert without_admin_audit(without_night_mail(without_pub_plan(without_winner_cards(migrate.schema_drift(engine))))) == []
    migrate._run(engine, config, command.downgrade, "0009_pub_seat_plan_image")
    assert "league_changes" not in inspect(engine).get_table_names()


# --- 0011_winner_cards ----------------------------------------------------------

def test_0011_adds_winner_card_columns_and_downgrades(engine):
    from alembic import command

    config = migrate.alembic_config()
    migrate._run(engine, config, command.upgrade, "0010_league_changes")
    assert "prize" not in {c["name"] for c in inspect(engine).get_columns("qr_codes")}
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO qr_codes (code, points, use_count) VALUES ('OLD-1', 3, 0)"))
    migrate._run(engine, config, command.upgrade, "0011_winner_cards")
    insp = inspect(engine)
    assert {"prize", "bound_team_id"} <= {c["name"] for c in insp.get_columns("qr_codes")}
    assert ("event_id", "prize") in {tuple(u["column_names"]) for u in insp.get_unique_constraints("qr_codes")}
    assert "ix_qr_codes_event_id" in {i["name"] for i in insp.get_indexes("qr_codes")}
    fk = next(fk for fk in insp.get_foreign_keys("qr_codes") if fk["name"] == "fk_qr_codes_bound_team_id")
    assert fk["options"].get("ondelete") == "SET NULL"
    with engine.connect() as conn:
        assert conn.execute(text("SELECT code, prize, bound_team_id FROM qr_codes")).one() == ("OLD-1", None, None)
    assert without_admin_audit(without_night_mail(without_pub_plan(migrate.schema_drift(engine)))) == []
    migrate._run(engine, config, command.downgrade, "0010_league_changes")
    insp = inspect(engine)
    assert "prize" not in {c["name"] for c in insp.get_columns("qr_codes")}
    assert "uq_qr_codes_event_prize" not in {u["name"] for u in insp.get_unique_constraints("qr_codes")}
    # The explicit event index stays (on MySQL it carries the event foreign key).
    assert "ix_qr_codes_event_id" in {i["name"] for i in insp.get_indexes("qr_codes")}
    with engine.connect() as conn:
        assert conn.execute(text("SELECT code FROM qr_codes")).scalar() == "OLD-1"
    # Up again over the kept index: only the missing pieces are added.
    migrate._run(engine, config, command.upgrade, "0011_winner_cards")
    assert without_admin_audit(without_night_mail(without_pub_plan(migrate.schema_drift(engine)))) == []


def test_0011_on_a_create_all_database_is_a_noop(engine):
    from alembic import command

    Base.metadata.create_all(bind=engine)
    migrate._run(engine, migrate.alembic_config(), command.stamp, "0010_league_changes")
    before = schema_snapshot(engine)
    migrate._run(engine, migrate.alembic_config(), command.upgrade, "0011_winner_cards")
    assert schema_snapshot(engine) == before
    assert without_night_mail(without_pub_plan(migrate.schema_drift(engine))) == []


# --- 0012_pub_entitlements -------------------------------------------------------

def test_0012_adds_pub_plan_columns_and_downgrades(engine):
    from alembic import command

    config = migrate.alembic_config()
    migrate._run(engine, config, command.upgrade, "0011_winner_cards")
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO pubs (name, slug, is_active) VALUES ('Irish Rover', 'irish-rover', 1)"))
    migrate._run(engine, config, command.upgrade, "0012_pub_entitlements")
    insp = inspect(engine)
    assert {"plan", "plan_status", "subscription_ref", "entitlement_issued_at", "entitlement_event_id"} <= {
        c["name"] for c in insp.get_columns("pubs")}
    index = next(i for i in insp.get_indexes("pubs") if i["name"] == "ix_pubs_subscription_ref")
    assert index["unique"]
    with engine.connect() as conn:
        # Existing pubs keep working: active, no plan.
        assert conn.execute(text("SELECT plan, plan_status, subscription_ref FROM pubs")).one() == (None, "active", None)
    assert without_admin_audit(without_night_mail(migrate.schema_drift(engine))) == []
    migrate._run(engine, config, command.downgrade, "0011_winner_cards")
    assert "plan_status" not in {c["name"] for c in inspect(engine).get_columns("pubs")}
    with engine.connect() as conn:
        assert conn.execute(text("SELECT name FROM pubs")).scalar() == "Irish Rover"


def test_0012_on_a_create_all_database_is_a_noop(engine):
    from alembic import command

    Base.metadata.create_all(bind=engine)
    migrate._run(engine, migrate.alembic_config(), command.stamp, "0011_winner_cards")
    before = schema_snapshot(engine)
    migrate._run(engine, migrate.alembic_config(), command.upgrade, "0012_pub_entitlements")
    assert schema_snapshot(engine) == before
    assert migrate.schema_drift(engine) == []


# --- 0013_night_mail ------------------------------------------------------------

def test_0013_adds_night_mail_opt_in_off_for_existing_users_and_downgrades(engine):
    from alembic import command

    config = migrate.alembic_config()
    migrate._run(engine, config, command.upgrade, "0012_pub_entitlements")
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO users (username, email) VALUES ('old', 'old@example.com')"))
    migrate._run(engine, config, command.upgrade, "0013_night_mail")
    insp = inspect(engine)
    assert NIGHT_MAIL_COLUMNS <= {c["name"] for c in insp.get_columns("users")}
    assert ("user_id", "event_id") in {tuple(u["column_names"]) for u in insp.get_unique_constraints(
        "night_mail_deliveries")}
    with engine.connect() as conn:
        assert conn.execute(text(
            "SELECT night_mail_opt_in, night_mail_opt_in_at, night_mail_opt_in_source, night_mail_opt_in_version"
            " FROM users")).one() == (0, None, None, None)
    assert without_admin_audit(migrate.schema_drift(engine)) == []
    migrate._run(engine, config, command.downgrade, "0012_pub_entitlements")
    insp = inspect(engine)
    assert "night_mail_deliveries" not in insp.get_table_names()
    assert not NIGHT_MAIL_COLUMNS & {c["name"] for c in insp.get_columns("users")}
    assert "plan_status" in {c["name"] for c in insp.get_columns("pubs")}
    migrate._run(engine, config, command.upgrade, "0013_night_mail")
    assert without_admin_audit(migrate.schema_drift(engine)) == []


def test_0013_on_a_create_all_database_is_a_noop(engine):
    from alembic import command

    Base.metadata.create_all(bind=engine)
    migrate._run(engine, migrate.alembic_config(), command.stamp, "0012_pub_entitlements")
    before = schema_snapshot(engine)
    migrate._run(engine, migrate.alembic_config(), command.upgrade, "0013_night_mail")
    assert schema_snapshot(engine) == before
    assert migrate.schema_drift(engine) == []


# --- 0014_admin_audit -----------------------------------------------------------

ADMIN_AUDIT = "0014_admin_audit"


def previous_revision(config):
    """The revision 0014 builds on (looked up: it is rechained when parallel revisions merge)."""
    from alembic.script import ScriptDirectory

    return ScriptDirectory.from_config(config).get_revision(ADMIN_AUDIT).down_revision


def test_0014_adds_admin_audit_and_downgrades(engine):
    from alembic import command

    config = migrate.alembic_config()
    previous = previous_revision(config)
    migrate._run(engine, config, command.upgrade, previous)
    assert "admin_audit" not in inspect(engine).get_table_names()
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO users (id, username, email) VALUES (1, 'admin', 'admin@example.com')"))
    migrate._run(engine, config, command.upgrade, ADMIN_AUDIT)
    insp = inspect(engine)
    assert "admin_audit" in insp.get_table_names()
    columns = {c["name"]: c for c in insp.get_columns("admin_audit")}
    assert {"created_at", "user_id", "username", "action", "target_model", "target_id", "target_label",
            "changes"} <= set(columns)
    assert columns["user_id"]["nullable"] is True
    fk = next(fk for fk in insp.get_foreign_keys("admin_audit") if fk["referred_table"] == "users")
    assert fk["options"].get("ondelete") == "SET NULL"
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO admin_audit (created_at, user_id, username, action, target_model) "
                          "VALUES ('2026-12-11', 1, 'admin', 'create', 'leagues')"))
    assert without_lead_language(without_later_tables(migrate.schema_drift(engine), WALLET_TABLES | API_KEY_TABLES | MCP_OAUTH_TABLES | PUB_WEBHOOK_TABLES)) == []
    migrate._run(engine, config, command.downgrade, previous)
    assert "admin_audit" not in inspect(engine).get_table_names()
    with engine.connect() as conn:
        assert conn.execute(text("SELECT username FROM users")).scalar() == "admin"
    migrate._run(engine, config, command.upgrade, ADMIN_AUDIT)
    assert "admin_audit" in inspect(engine).get_table_names()


def test_0014_on_a_create_all_database_is_a_noop(engine):
    from alembic import command

    config = migrate.alembic_config()
    previous = previous_revision(config)
    Base.metadata.create_all(bind=engine)
    migrate._run(engine, config, command.stamp, previous)
    before = schema_snapshot(engine)
    migrate._run(engine, config, command.upgrade, ADMIN_AUDIT)
    assert schema_snapshot(engine) == before


# --- 0016_wallet_passes ---------------------------------------------------------

WALLET = "0016_wallet_passes"


def test_0016_adds_wallet_tables_and_downgrades(engine):
    from alembic import command
    from alembic.script import ScriptDirectory

    config = migrate.alembic_config()
    previous = ScriptDirectory.from_config(config).get_revision(WALLET).down_revision
    migrate._run(engine, config, command.upgrade, previous)
    assert not WALLET_TABLES & set(inspect(engine).get_table_names())
    migrate._run(engine, config, command.upgrade, WALLET)
    insp = inspect(engine)
    assert WALLET_TABLES <= set(insp.get_table_names())
    fks = {fk["referred_table"]: fk["options"].get("ondelete") for fk in insp.get_foreign_keys("wallet_passes")}
    assert fks == {"users": "CASCADE", "teams": "CASCADE"}
    assert without_lead_language(without_later_tables(migrate.schema_drift(engine), API_KEY_TABLES | MCP_OAUTH_TABLES | PUB_WEBHOOK_TABLES)) == []
    migrate._run(engine, config, command.downgrade, previous)
    assert not WALLET_TABLES & set(inspect(engine).get_table_names())


def test_0016_on_a_create_all_database_is_a_noop(engine):
    from alembic import command
    from alembic.script import ScriptDirectory

    config = migrate.alembic_config()
    previous = ScriptDirectory.from_config(config).get_revision(WALLET).down_revision
    Base.metadata.create_all(bind=engine)
    migrate._run(engine, config, command.stamp, previous)
    before = schema_snapshot(engine)
    migrate._run(engine, config, command.upgrade, WALLET)
    assert schema_snapshot(engine) == before


# --- 0017_api_keys --------------------------------------------------------------

API_KEYS = "0017_api_keys"


def test_0017_adds_api_keys_and_downgrades(engine):
    from alembic import command
    from alembic.script import ScriptDirectory

    config = migrate.alembic_config()
    previous = ScriptDirectory.from_config(config).get_revision(API_KEYS).down_revision
    migrate._run(engine, config, command.upgrade, previous)
    assert "api_keys" not in inspect(engine).get_table_names()
    migrate._run(engine, config, command.upgrade, API_KEYS)
    insp = inspect(engine)
    columns = {c["name"]: c for c in insp.get_columns("api_keys")}
    assert {"league_id", "user_id", "name", "prefix", "key_hash", "scopes", "created_at", "last_used_at",
            "expires_at", "revoked_at"} <= set(columns)
    assert columns["key_hash"]["nullable"] is False
    fks = {fk["referred_table"]: fk for fk in insp.get_foreign_keys("api_keys")}
    assert fks["leagues"]["options"].get("ondelete") == "CASCADE"
    assert fks["users"]["options"].get("ondelete") == "CASCADE"
    migrate._run(engine, config, command.downgrade, previous)
    assert "api_keys" not in inspect(engine).get_table_names()
    migrate._run(engine, config, command.upgrade, "head")
    assert without_lead_language(migrate.schema_drift(engine)) == []


def test_0017_on_a_create_all_database_is_a_noop(engine):
    from alembic import command
    from alembic.script import ScriptDirectory

    config = migrate.alembic_config()
    previous = ScriptDirectory.from_config(config).get_revision(API_KEYS).down_revision
    Base.metadata.create_all(bind=engine)
    migrate._run(engine, config, command.stamp, previous)
    before = schema_snapshot(engine)
    migrate._run(engine, config, command.upgrade, API_KEYS)
    assert schema_snapshot(engine) == before


MCP_OAUTH = "0018_mcp_oauth"


def test_0017_adds_mcp_oauth_tables_and_downgrades(engine):
    from alembic import command
    from alembic.script import ScriptDirectory

    config = migrate.alembic_config()
    previous = ScriptDirectory.from_config(config).get_revision(MCP_OAUTH).down_revision
    migrate._run(engine, config, command.upgrade, previous)
    assert not MCP_OAUTH_TABLES & set(inspect(engine).get_table_names())
    migrate._run(engine, config, command.upgrade, MCP_OAUTH)
    insp = inspect(engine)
    assert MCP_OAUTH_TABLES <= set(insp.get_table_names())
    fk = next(fk for fk in insp.get_foreign_keys("mcp_oauth_grants") if fk["referred_table"] == "users")
    assert fk["options"].get("ondelete") == "CASCADE"
    migrate._run(engine, config, command.downgrade, previous)
    assert not MCP_OAUTH_TABLES & set(inspect(engine).get_table_names())
    migrate._run(engine, config, command.upgrade, "head")
    assert without_lead_language(without_later_tables(migrate.schema_drift(engine), PUB_WEBHOOK_TABLES)) == []


# --- 0019_pub_webhooks ------------------------------------------------------------

PUB_WEBHOOKS = "0019_pub_webhooks"


def test_0019_adds_webhook_tables_and_downgrades(engine):
    from alembic import command
    from alembic.script import ScriptDirectory

    config = migrate.alembic_config()
    previous = ScriptDirectory.from_config(config).get_revision(PUB_WEBHOOKS).down_revision
    migrate._run(engine, config, command.upgrade, previous)
    assert not PUB_WEBHOOK_TABLES & set(inspect(engine).get_table_names())
    migrate._run(engine, config, command.upgrade, PUB_WEBHOOKS)
    insp = inspect(engine)
    assert PUB_WEBHOOK_TABLES <= set(insp.get_table_names())
    fks = {fk["referred_table"]: fk["options"].get("ondelete") for fk in insp.get_foreign_keys("webhook_deliveries")}
    assert fks == {"pub_webhooks": "CASCADE", "events": "SET NULL"}
    assert without_lead_language(migrate.schema_drift(engine)) == []
    migrate._run(engine, config, command.downgrade, previous)
    assert not PUB_WEBHOOK_TABLES & set(inspect(engine).get_table_names())


def test_0019_on_a_create_all_database_is_a_noop(engine):
    from alembic import command
    from alembic.script import ScriptDirectory

    config = migrate.alembic_config()
    previous = ScriptDirectory.from_config(config).get_revision(PUB_WEBHOOKS).down_revision
    Base.metadata.create_all(bind=engine)
    migrate._run(engine, config, command.stamp, previous)
    before = schema_snapshot(engine)
    migrate._run(engine, config, command.upgrade, PUB_WEBHOOKS)
    assert schema_snapshot(engine) == before


# --- 0020_pub_lead_language -----------------------------------------------------

def test_0020_adds_lead_language_rover_plays_in_english_and_downgrades(engine):
    from alembic import command

    config = migrate.alembic_config()
    migrate._run(engine, config, command.upgrade, "0019_pub_webhooks")
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO pubs (name, slug, is_active) VALUES ('Irish Rover', 'irish-rover', 1)"))
        conn.execute(text("INSERT INTO pubs (name, slug, is_active) VALUES ('Other Pub', 'other-pub', 1)"))
    migrate._run(engine, config, command.upgrade, "0020_pub_lead_language")
    with engine.connect() as conn:
        assert dict(conn.execute(text("SELECT slug, lead_language FROM pubs")).all()) == {
            "irish-rover": "en", "other-pub": "de"}
    assert without_white_label(without_later_tables(migrate.schema_drift(engine), PUSH_TABLES)) == []
    migrate._run(engine, config, command.downgrade, "0019_pub_webhooks")
    assert "lead_language" not in {c["name"] for c in inspect(engine).get_columns("pubs")}
    migrate._run(engine, config, command.upgrade, "0020_pub_lead_language")
    assert without_white_label(without_later_tables(migrate.schema_drift(engine), PUSH_TABLES)) == []


# --- 0021_push_subscriptions ----------------------------------------------------

def test_0021_adds_push_tables_and_downgrades(engine):
    from alembic import command

    config = migrate.alembic_config()
    migrate._run(engine, config, command.upgrade, "0020_pub_lead_language")
    assert not PUSH_TABLES & set(inspect(engine).get_table_names())
    migrate._run(engine, config, command.upgrade, "0021_push_subscriptions")
    insp = inspect(engine)
    assert PUSH_TABLES <= set(insp.get_table_names())
    fks = {fk["referred_table"]: fk["options"].get("ondelete") for fk in insp.get_foreign_keys("push_deliveries")}
    assert fks == {"users": "CASCADE", "events": "CASCADE"}
    assert without_white_label(migrate.schema_drift(engine)) == []
    migrate._run(engine, config, command.downgrade, "0020_pub_lead_language")
    assert not PUSH_TABLES & set(inspect(engine).get_table_names())


def test_0021_on_a_create_all_database_is_a_noop(engine):
    from alembic import command

    config = migrate.alembic_config()
    Base.metadata.create_all(bind=engine)
    migrate._run(engine, config, command.stamp, "0020_pub_lead_language")
    before = schema_snapshot(engine)
    migrate._run(engine, config, command.upgrade, "0021_push_subscriptions")
    assert schema_snapshot(engine) == before


# --- 0022_pub_white_label -------------------------------------------------------

def test_0022_adds_pub_theme_and_home_pub_and_downgrades(engine):
    from alembic import command

    config = migrate.alembic_config()
    migrate._run(engine, config, command.upgrade, "0021_push_subscriptions")
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO pubs (name, slug, is_active) VALUES ('Irish Rover', 'irish-rover', 1)"))
    migrate._run(engine, config, command.upgrade, "0022_pub_white_label")
    insp = inspect(engine)
    assert WHITE_LABEL_PUB_COLUMNS <= {c["name"] for c in insp.get_columns("pubs")}
    fks = {fk["name"]: fk["options"].get("ondelete") for fk in insp.get_foreign_keys("users")}
    assert fks.get("fk_users_home_pub_id") == "SET NULL"
    with engine.connect() as conn:
        assert conn.execute(text("SELECT is_demo, app_name FROM pubs")).one() == (0, None)
    assert without_signups(migrate.schema_drift(engine)) == []
    migrate._run(engine, config, command.downgrade, "0021_push_subscriptions")
    assert "home_pub_id" not in {c["name"] for c in inspect(engine).get_columns("users")}
    assert not WHITE_LABEL_PUB_COLUMNS & {c["name"] for c in inspect(engine).get_columns("pubs")}


def test_0022_on_a_create_all_database_is_a_noop(engine):
    from alembic import command

    config = migrate.alembic_config()
    Base.metadata.create_all(bind=engine)
    migrate._run(engine, config, command.stamp, "0021_push_subscriptions")
    before = schema_snapshot(engine)
    migrate._run(engine, config, command.upgrade, "0022_pub_white_label")
    assert schema_snapshot(engine) == before


# --- 0023_night_signups_wallet_news ---------------------------------------------

def test_0023_adds_signups_and_wallet_news_and_downgrades(engine):
    from alembic import command

    config = migrate.alembic_config()
    migrate._run(engine, config, command.upgrade, "0022_pub_white_label")
    assert not SIGNUP_TABLES & set(inspect(engine).get_table_names())
    migrate._run(engine, config, command.upgrade, "0023_night_signups_wallet_news")
    insp = inspect(engine)
    assert SIGNUP_TABLES <= set(insp.get_table_names())
    assert "news_key" in {c["name"] for c in insp.get_columns("wallet_passes")}
    fks = {fk["referred_table"]: fk["options"].get("ondelete") for fk in insp.get_foreign_keys("team_night_signups")}
    assert fks == {"teams": "CASCADE", "events": "CASCADE", "users": "SET NULL"}
    assert without_sheet_checkins(without_later_tables(migrate.schema_drift(engine), MOBILE_TABLES)) == []
    migrate._run(engine, config, command.downgrade, "0022_pub_white_label")
    insp = inspect(engine)
    assert not SIGNUP_TABLES & set(insp.get_table_names())
    assert "news_key" not in {c["name"] for c in insp.get_columns("wallet_passes")}


def test_0023_on_a_create_all_database_is_a_noop(engine):
    from alembic import command

    config = migrate.alembic_config()
    Base.metadata.create_all(bind=engine)
    migrate._run(engine, config, command.stamp, "0022_pub_white_label")
    before = schema_snapshot(engine)
    migrate._run(engine, config, command.upgrade, "0023_night_signups_wallet_news")
    assert schema_snapshot(engine) == before


# --- 0024_mobile_app ------------------------------------------------------------

def test_0024_adds_mobile_tables_and_downgrades(engine):
    from alembic import command

    config = migrate.alembic_config()
    migrate._run(engine, config, command.upgrade, "0023_night_signups_wallet_news")
    assert not MOBILE_TABLES & set(inspect(engine).get_table_names())
    migrate._run(engine, config, command.upgrade, "0024_mobile_app")
    insp = inspect(engine)
    assert MOBILE_TABLES <= set(insp.get_table_names())
    fks = {fk["referred_table"]: fk["options"].get("ondelete") for fk in insp.get_foreign_keys("mobile_devices")}
    assert fks == {"users": "CASCADE"}
    assert without_sheet_checkins(migrate.schema_drift(engine)) == []
    migrate._run(engine, config, command.downgrade, "0023_night_signups_wallet_news")
    assert not MOBILE_TABLES & set(inspect(engine).get_table_names())


def test_0024_on_a_create_all_database_is_a_noop(engine):
    from alembic import command

    config = migrate.alembic_config()
    Base.metadata.create_all(bind=engine)
    migrate._run(engine, config, command.stamp, "0023_night_signups_wallet_news")
    before = schema_snapshot(engine)
    migrate._run(engine, config, command.upgrade, "0024_mobile_app")
    assert schema_snapshot(engine) == before


# --- 0025_sheet_checkins ---------------------------------------------------------

def test_0025_adds_sheet_checkins_and_downgrades(engine):
    from alembic import command

    config = migrate.alembic_config()
    migrate._run(engine, config, command.upgrade, "0024_mobile_app")
    assert not SHEET_TABLES & set(inspect(engine).get_table_names())
    migrate._run(engine, config, command.upgrade, "0025_sheet_checkins")
    insp = inspect(engine)
    assert SHEET_TABLES <= set(insp.get_table_names())
    assert "sheet_codes" in {c["name"] for c in insp.get_columns("event_results")}
    fks = {fk["referred_table"]: fk["options"].get("ondelete") for fk in insp.get_foreign_keys("sheet_checkins")}
    assert fks == {"events": "CASCADE", "users": "SET NULL"}
    assert without_pub_qr(migrate.schema_drift(engine)) == []
    migrate._run(engine, config, command.downgrade, "0024_mobile_app")
    insp = inspect(engine)
    assert not SHEET_TABLES & set(insp.get_table_names())
    assert "sheet_codes" not in {c["name"] for c in insp.get_columns("event_results")}


def test_0025_on_a_create_all_database_is_a_noop(engine):
    from alembic import command

    config = migrate.alembic_config()
    Base.metadata.create_all(bind=engine)
    migrate._run(engine, config, command.stamp, "0024_mobile_app")
    before = schema_snapshot(engine)
    migrate._run(engine, config, command.upgrade, "0025_sheet_checkins")
    assert schema_snapshot(engine) == before


# --- 0026_pub_qr_enabled ----------------------------------------------------------

def test_0026_adds_pub_qr_enabled_default_on_and_downgrades(engine):
    from alembic import command

    config = migrate.alembic_config()
    migrate._run(engine, config, command.upgrade, "0025_sheet_checkins")
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO pubs (name, slug) VALUES ('Rover', 'rover')"))
    assert "qr_enabled" not in {c["name"] for c in inspect(engine).get_columns("pubs")}
    migrate._run(engine, config, command.upgrade, "0026_pub_qr_enabled")
    with engine.connect() as conn:
        assert bool(conn.execute(text("SELECT qr_enabled FROM pubs WHERE slug = 'rover'")).scalar()) is True
    assert migrate.schema_drift(engine) == []
    migrate._run(engine, config, command.downgrade, "0025_sheet_checkins")
    assert "qr_enabled" not in {c["name"] for c in inspect(engine).get_columns("pubs")}
