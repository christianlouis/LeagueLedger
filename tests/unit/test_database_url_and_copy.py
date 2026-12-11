"""Database configuration from the environment and the MySQL -> PostgreSQL copy tool (#183).

The copy tool is dialect-agnostic apart from the sequence reset, so it is
tested here on SQLite files; tests/unit/test_postgres.py repeats it against a
real PostgreSQL (and MySQL in CI).
"""
import pytest
from sample_data import seed
from sqlalchemy import create_engine, func, select, text

from app import db, migrate
from app.models import Base, League, User
from app.tools import mysql_to_postgres as tool

# --------------------------------------------------------------------------- #
# app.db: DATABASE_URL / DB_DRIVER
# --------------------------------------------------------------------------- #

def test_default_is_mysql_from_db_variables():
    url = db.database_url({"DB_HOST": "mysql", "DB_USER": "u", "DB_PASS": "p", "DB_NAME": "ll"})
    assert url.drivername == "mysql+pymysql"
    assert (url.host, url.port, url.username, url.password, url.database) == ("mysql", 3306, "u", "p", "ll")


def test_db_driver_postgresql_uses_psycopg_and_port_5432():
    url = db.database_url({"DB_DRIVER": "postgresql", "DB_HOST": "pg-rw", "DB_USER": "app", "DB_PASS": "x",
                           "DB_NAME": "leagueledger"})
    assert url.drivername == "postgresql+psycopg"
    assert url.port == 5432
    assert db.database_url({"DB_DRIVER": "postgres", "DB_PORT": "6432"}).port == 6432


def test_password_with_special_characters_needs_no_escaping():
    url = db.database_url({"DB_DRIVER": "postgresql", "DB_PASS": "p@ss:/w#rd?"})
    assert url.password == "p@ss:/w#rd?"
    assert url.host == "localhost"


@pytest.mark.parametrize("raw, driver", [
    ("postgresql://app@pg-rw:5432/app", "postgresql+psycopg"),
    ("postgres://app@pg-rw/app", "postgresql+psycopg"),
    ("postgresql+psycopg://app@pg-rw/app", "postgresql+psycopg"),
    ("mysql://u:p@mysql/ll", "mysql+pymysql"),
    ("sqlite:///x.db", "sqlite"),
])
def test_database_url_wins_and_gets_the_installed_driver(raw, driver):
    url = db.database_url({"DATABASE_URL": raw, "DB_DRIVER": "mysql", "DB_HOST": "ignored"})
    assert url.drivername == driver


def test_unknown_driver_is_refused():
    with pytest.raises(ValueError):
        db.database_url({"DB_DRIVER": "oracle"})


def test_url_string_never_shows_the_password():
    url = db.database_url({"DB_DRIVER": "postgresql", "DB_PASS": "topsecret"})
    assert "topsecret" not in str(url)


# --------------------------------------------------------------------------- #
# app.tools.mysql_to_postgres on SQLite
# --------------------------------------------------------------------------- #

def copy(source, target, **kwargs):
    """The copy tool between SQLite files (the MySQL -> PostgreSQL rule is tested on its own)."""
    return tool.copy_database(source, target, require_mysql_to_postgres=False, **kwargs)


@pytest.fixture()
def sqlite_cli(monkeypatch):
    """main() between SQLite files."""
    check = tool.check_endpoints
    monkeypatch.setattr(tool, "check_endpoints",
                        lambda s, t, **kw: check(s, t, require_mysql_to_postgres=False))


@pytest.fixture()
def source(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'source.db'}")
    migrate.migrate(engine)
    seed(engine)
    yield engine
    engine.dispose()


@pytest.fixture()
def target(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'target.db'}")
    migrate.migrate(engine)
    yield engine
    engine.dispose()


def _counts(engine):
    with engine.connect() as conn:
        return {t.name: conn.execute(select(func.count()).select_from(t)).scalar()
                for t in Base.metadata.sorted_tables}


def test_copy_into_a_freshly_migrated_database(source, target):
    reports = copy(source, target)
    assert all(r.ok for r in reports)
    assert _counts(target) == _counts(source)
    assert {r.name for r in reports} == set(Base.metadata.tables)
    with target.connect() as conn:
        # ids preserved, the seeded default league replaced by the source's
        names = conn.execute(select(League.id, League.slug).order_by(League.id)).all()
        assert [tuple(n) for n in names] == [(1, "default"), (2, "rover")]
        admin = conn.execute(select(User.is_admin, User.privacy_settings, User.email)
                             .where(User.username == "Christian")).one()
        assert admin.is_admin is True
        assert admin.privacy_settings == {"email": "private", "teams": "public"}
        assert admin.email == "Christian@Example.org"
        logo = conn.execute(text("SELECT logo_png FROM venue_brands")).scalar()
        assert logo.startswith(b"\x89PNG") and len(logo) == 264


def test_non_empty_target_is_refused_without_truncate(source, target):
    copy(source, target)
    before = _counts(target)
    with pytest.raises(tool.CopyRefused, match="not empty"):
        copy(source, target)
    assert _counts(target) == before


def test_truncate_replaces_target_data(source, target):
    seed(target)  # unrelated data in the target
    with target.begin() as conn:
        conn.execute(text("UPDATE users SET username = 'stale' WHERE username = 'jörg'"))
    reports = copy(source, target, truncate=True)
    assert all(r.ok for r in reports)
    assert _counts(target) == _counts(source)
    with target.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM users WHERE username = 'stale'")).scalar() == 0


def test_revision_mismatch_is_refused(source, target):
    with target.begin() as conn:
        conn.execute(text("UPDATE alembic_version SET version_num = '0013_night_mail'"))
    with pytest.raises(tool.CopyRefused, match="revisions differ"):
        copy(source, target)


def test_target_without_schema_is_refused(source, tmp_path):
    empty = create_engine(f"sqlite:///{tmp_path / 'empty.db'}")
    with pytest.raises(tool.CopyRefused, match="no Alembic schema"):
        copy(source, empty)


def test_failed_copy_leaves_target_unchanged(source, target):
    before = _counts(target)
    with source.begin() as conn:
        conn.execute(text("INSERT INTO users (id, username, email) VALUES (99, 'Dup', 'christian@example.org')"))
    with target.begin() as conn:
        # A constraint the source lacks: the second user breaks it in the middle of the copy.
        conn.execute(text("CREATE UNIQUE INDEX ux_test_email_lower ON users (lower(email))"))
    with pytest.raises(tool.CopyRefused, match="Integrity error while copying users"):
        copy(source, target)
    assert _counts(target) == before


def test_main_prints_counts_but_no_row_data(source, target, capsys, monkeypatch, sqlite_cli):
    monkeypatch.setenv("SOURCE_DATABASE_URL", str(source.url))
    monkeypatch.setenv("TARGET_DATABASE_URL", str(target.url))
    assert tool.main([]) == 0
    out = capsys.readouterr()
    text_out = out.out + out.err
    assert "users" in text_out and "TOTAL" in text_out
    for secret in ("Christian@Example.org", "Quizzy", "sample-code-1"):
        assert secret not in text_out


def test_main_refusal_exits_1(source, target, monkeypatch):
    copy(source, target)
    assert tool.main(["--source", str(source.url), "--target", str(target.url)]) == 1


def test_source_only_tables_and_columns_are_skipped_and_listed(source, target):
    with source.begin() as conn:
        conn.execute(text("CREATE TABLE qr_tickets (id INTEGER PRIMARY KEY)"))
        conn.execute(text("ALTER TABLE users ADD COLUMN legacy_flag INTEGER"))
    reports = copy(source, target)
    users = next(r for r in reports if r.name == "users")
    assert users.skipped_source_columns == ["legacy_flag"]
    assert "qr_tickets" not in {r.name for r in reports}
    assert "source-only columns not copied: legacy_flag" in tool.summary(reports)


# --------------------------------------------------------------------------- #
# Review follow-ups (#183)
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("driver", ["mysql", "postgresql"])
def test_legacy_db_user_and_pass_are_percent_decoded_like_before(driver):
    url = db.database_url({"DB_DRIVER": driver, "DB_USER": "app%2Badmin", "DB_PASS": "p%40ss%25w"})
    assert (url.username, url.password) == ("app+admin", "p@ss%w")
    # A lone % that is no escape stays as it is (make_url did the same).
    assert db.database_url({"DB_DRIVER": driver, "DB_PASS": "100%"}).password == "100%"


def test_legacy_mysql_url_is_identical_to_the_old_f_string_url():
    from sqlalchemy.engine import make_url

    env = {"DB_HOST": "mysql", "DB_PORT": "3306", "DB_NAME": "pubquiz_db", "DB_USER": "pubquiz_user",
           "DB_PASS": "Zw%C3%B6lf%26zehn"}
    old = make_url(f"mysql+pymysql://{env['DB_USER']}:{env['DB_PASS']}@{env['DB_HOST']}:{env['DB_PORT']}/"
                   f"{env['DB_NAME']}")
    new = db.database_url(env)
    assert new.render_as_string(hide_password=False) == old.render_as_string(hide_password=False)
    assert new.password == "Zwölf&zehn"


def test_describe_names_backend_host_and_database_but_no_credentials():
    url = db.database_url({"DATABASE_URL": "postgresql://leagueuser:topsecret@pg-rw.prod:5432/app"})
    text_out = db.describe(url)
    assert text_out == "postgresql on pg-rw.prod:5432, database app"
    assert "leagueuser" not in text_out and "topsecret" not in text_out


def test_migrate_logs_the_backend_without_credentials(tmp_path, caplog):
    engine = create_engine(f"sqlite:///{tmp_path / 'm.db'}")
    with caplog.at_level("INFO", logger="app.migrate"):
        assert migrate.main(engine) == 0
    assert "Migrating sqlite on local, database" in caplog.text


def test_startup_seeding_waits_briefly_for_the_lock_then_skips(monkeypatch, caplog):
    import contextlib

    from app import db_init

    seen = {}

    @contextlib.contextmanager
    def busy(bind, timeout):
        seen["timeout"] = timeout
        raise migrate.LockTimeout("held elsewhere")
        yield  # pragma: no cover

    monkeypatch.setattr(migrate, "migration_lock", busy)
    monkeypatch.setattr(db_init, "_seed_startup_steps", lambda: pytest.fail("seeded without the lock"))
    with caplog.at_level("WARNING"):
        db_init.seed_startup_data(bind=object())
    assert seen["timeout"] == db_init.SEED_LOCK_TIMEOUT_SECONDS == 30
    assert migrate.LOCK_TIMEOUT_SECONDS == 600  # migrations keep the long wait
    assert "Startup data steps skipped" in caplog.text


def test_startup_seeding_runs_under_the_lock(monkeypatch, tmp_path):
    from app import db_init

    calls = []
    monkeypatch.setattr(db_init, "_seed_startup_steps", lambda: calls.append("seeded"))
    db_init.seed_startup_data(bind=create_engine(f"sqlite:///{tmp_path / 's.db'}"))
    assert calls == ["seeded"]


def test_copy_refuses_anything_but_mysql_to_postgres(source, target):
    before = _counts(target)
    with pytest.raises(tool.CopyRefused, match="Source must be MySQL and target PostgreSQL"):
        tool.copy_database(source, target)
    assert _counts(target) == before


def test_copy_refuses_swapped_urls():
    mysql = create_engine("mysql+pymysql://app@mysql.prod:3306/leagueledger")
    pg = create_engine("postgresql+psycopg://app@pg-rw.prod:5432/app")
    tool.check_endpoints(mysql, pg)  # the right way round
    with pytest.raises(tool.CopyRefused, match="swapped"):
        tool.check_endpoints(pg, mysql)


def test_main_refuses_swapped_urls_without_connecting(capsys):
    # Nothing listens there: the refusal comes before any connection.
    assert tool.main(["--source", "postgresql://app@pg-rw.invalid/app",
                      "--target", "mysql://app@mysql.invalid/leagueledger"]) == 1


@pytest.mark.parametrize("a, b", [
    ("mysql://a@DB.example:3306/ll", "mysql+pymysql://b@db.example/ll"),
    ("postgresql://a@localhost/app", "postgresql+psycopg://b@127.0.0.1:5432/app"),
])
def test_same_host_port_and_database_is_refused(a, b):
    with pytest.raises(tool.CopyRefused, match="same database"):
        tool.check_endpoints(create_engine(db.normalize_url(a)), create_engine(db.normalize_url(b)),
                             require_mysql_to_postgres=False)


def test_other_database_on_the_same_server_is_allowed():
    tool.check_endpoints(create_engine("postgresql+psycopg://a@pg/one"), create_engine("postgresql+psycopg://a@pg/two"),
                         require_mysql_to_postgres=False)


def test_copy_into_itself_is_refused(source):
    before = _counts(source)
    with pytest.raises(tool.CopyRefused, match="same database"):
        copy(source, create_engine(str(source.url)))
    assert _counts(source) == before


def test_empty_source_is_refused(tmp_path, target):
    empty = create_engine(f"sqlite:///{tmp_path / 'empty-source.db'}")
    migrate.migrate(empty)  # only the seeded default league
    with pytest.raises(tool.CopyRefused, match="no rows"):
        copy(empty, target)
    with empty.begin() as conn:
        conn.execute(text("DELETE FROM leagues"))
    with pytest.raises(tool.CopyRefused, match="no rows"):
        copy(empty, target)
    assert _counts(target)["leagues"] == 1


def test_json_sql_null_stays_sql_null(source, target):
    with source.begin() as conn:
        conn.execute(text("UPDATE users SET privacy_settings = NULL WHERE username = 'jörg'"))
        conn.execute(text("UPDATE event_results SET round_scores = NULL WHERE rank = 2"))
    copy(source, target)
    with target.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM users WHERE username = 'jörg' "
                                 "AND privacy_settings IS NULL")).scalar() == 1
        assert conn.execute(text("SELECT COUNT(*) FROM event_results WHERE rank = 2 "
                                 "AND round_scores IS NULL")).scalar() == 1
        # JSON values themselves are unchanged.
        assert conn.execute(select(User.privacy_settings).where(User.username == "Christian")).scalar() == {
            "email": "private", "teams": "public"}


def test_tables_with_binary_columns_are_copied_in_small_batches():
    tables = Base.metadata.tables
    assert tool._batch_size(tables["venue_brands"], 500) == tool.BINARY_BATCH_SIZE == 5
    assert tool._batch_size(tables["pubs"], 500) == 5  # seat plan picture
    assert tool._batch_size(tables["pubs"], 2) == 2
    assert tool._batch_size(tables["users"], 500) == 500


def test_binary_batches_reach_the_target(source, target, monkeypatch):
    sizes = []
    original = tool._copy_table

    def spy(src, dst, table, inspector, report, batch_size):
        sizes.append((table.name, batch_size))
        return original(src, dst, table, inspector, report, batch_size)

    monkeypatch.setattr(tool, "_copy_table", spy)
    reports = copy(source, target)
    assert all(r.ok for r in reports)
    assert ("venue_brands", 5) in sizes and ("users", tool.DEFAULT_BATCH_SIZE) in sizes


def test_non_database_error_names_the_table_but_no_values(source, target, monkeypatch):
    before = _counts(target)
    original = tool._copy_table

    def broken(src, dst, table, *args):
        if table.name == "teams":
            raise ValueError("Christian@Example.org cannot be converted")
        return original(src, dst, table, *args)

    monkeypatch.setattr(tool, "_copy_table", broken)
    with pytest.raises(tool.CopyRefused) as info:
        copy(source, target)
    message = str(info.value)
    assert "teams" in message and "ValueError" in message
    assert "Christian" not in message
    assert _counts(target) == before


def test_integrity_error_names_table_sqlstate_and_constraint(source, target):
    with source.begin() as conn:
        conn.execute(text("INSERT INTO users (id, username, email) VALUES (99, 'Dup', 'christian@example.org')"))
    with target.begin() as conn:
        conn.execute(text("CREATE UNIQUE INDEX ux_test_email_lower ON users (lower(email))"))
    with pytest.raises(tool.CopyRefused) as info:
        copy(source, target)
    message = str(info.value)
    assert "users" in message and "SQLSTATE" in message and "constraint" in message
    assert "example.org" not in message


def test_source_counts_come_from_the_copy_snapshot(source, target):
    reports = copy(source, target)
    # Writes after the copy do not change the report (no second count outside the snapshot).
    with source.begin() as conn:
        conn.execute(text("INSERT INTO pub_tables (pub_id, label, seats) VALUES (1, 'Tisch 2', 4)"))
    assert all(r.ok for r in reports)
    assert next(r for r in reports if r.name == "pub_tables").source_rows == 1


# --------------------------------------------------------------------------- #
# Slugs and invitation e-mails (lower-case input; MySQL compares without case anyway)
# --------------------------------------------------------------------------- #

def test_slug_lookups_ignore_the_case_of_the_input(source):
    from sqlalchemy.orm import Session

    from app.views.leagues import league_by_slug
    from app.views.pub_pages import pub_by_slug
    from app.views.public import _league_by_slug

    with Session(source) as session:
        assert league_by_slug(session, "Rover").slug == "rover"
        assert _league_by_slug(session, "ROVER").slug == "rover"
        assert pub_by_slug(session, "Irish-Rover").slug == "irish-rover"
        assert league_by_slug(session, "nope") is None


def test_open_invitation_is_found_whatever_the_stored_case(source):
    from datetime import datetime

    from sqlalchemy.orm import Session

    from app import invitations
    from app.models import Invitation

    with Session(source) as session:
        admin = session.query(User).filter(User.username == "Christian").one()
        league = session.query(League).filter(League.slug == "rover").one()
        first = invitations.invite(session, admin, "Wirt@Example.org", invitations.ROLE_QUIZMASTER,
                                   league_id=league.id, venue="Irish Rover")
        session.commit()
        # A row written before the address was normalised (or copied from MySQL).
        first.invitation.email = "Wirt@Example.org"
        first.invitation.last_sent_at = datetime(2020, 1, 1)  # past the resend cooldown
        session.commit()
        again = invitations.invite(session, admin, "wirt@example.org", invitations.ROLE_QUIZMASTER,
                                   league_id=league.id, venue="Irish Rover")
        assert again.resent is True and again.invitation.id == first.invitation.id
        assert session.query(Invitation).count() == 1
