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
    ("postgresql://app:secret@pg-rw:5432/app", "postgresql+psycopg"),
    ("postgres://app:secret@pg-rw/app", "postgresql+psycopg"),
    ("postgresql+psycopg://app:secret@pg-rw/app", "postgresql+psycopg"),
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
    reports = tool.copy_database(source, target)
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
    tool.copy_database(source, target)
    before = _counts(target)
    with pytest.raises(tool.CopyRefused, match="not empty"):
        tool.copy_database(source, target)
    assert _counts(target) == before


def test_truncate_replaces_target_data(source, target):
    seed(target)  # unrelated data in the target
    with target.begin() as conn:
        conn.execute(text("UPDATE users SET username = 'stale' WHERE username = 'jörg'"))
    reports = tool.copy_database(source, target, truncate=True)
    assert all(r.ok for r in reports)
    assert _counts(target) == _counts(source)
    with target.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM users WHERE username = 'stale'")).scalar() == 0


def test_revision_mismatch_is_refused(source, target):
    with target.begin() as conn:
        conn.execute(text("UPDATE alembic_version SET version_num = '0013_night_mail'"))
    with pytest.raises(tool.CopyRefused, match="revisions differ"):
        tool.copy_database(source, target)


def test_target_without_schema_is_refused(source, tmp_path):
    empty = create_engine(f"sqlite:///{tmp_path / 'empty.db'}")
    with pytest.raises(tool.CopyRefused, match="no Alembic schema"):
        tool.copy_database(source, empty)


def test_failed_copy_leaves_target_unchanged(source, target):
    before = _counts(target)
    with source.begin() as conn:
        conn.execute(text("INSERT INTO users (id, username, email) VALUES (99, 'Dup', 'christian@example.org')"))
    with target.begin() as conn:
        # A constraint the source lacks: the second user breaks it in the middle of the copy.
        conn.execute(text("CREATE UNIQUE INDEX ux_test_email_lower ON users (lower(email))"))
    with pytest.raises(tool.CopyRefused, match="Integrity error while copying users"):
        tool.copy_database(source, target)
    assert _counts(target) == before


def test_main_prints_counts_but_no_row_data(source, target, capsys, monkeypatch):
    monkeypatch.setenv("SOURCE_DATABASE_URL", str(source.url))
    monkeypatch.setenv("TARGET_DATABASE_URL", str(target.url))
    assert tool.main([]) == 0
    out = capsys.readouterr()
    text_out = out.out + out.err
    assert "users" in text_out and "TOTAL" in text_out
    for secret in ("Christian@Example.org", "Quizzy", "sample-code-1"):
        assert secret not in text_out


def test_main_refusal_exits_1(source, target, monkeypatch):
    tool.copy_database(source, target)
    assert tool.main(["--source", str(source.url), "--target", str(target.url)]) == 1


def test_source_only_tables_and_columns_are_skipped_and_listed(source, target):
    with source.begin() as conn:
        conn.execute(text("CREATE TABLE qr_tickets (id INTEGER PRIMARY KEY)"))
        conn.execute(text("ALTER TABLE users ADD COLUMN legacy_flag INTEGER"))
    reports = tool.copy_database(source, target)
    users = next(r for r in reports if r.name == "users")
    assert users.skipped_source_columns == ["legacy_flag"]
    assert "qr_tickets" not in {r.name for r in reports}
    assert "source-only columns not copied: legacy_flag" in tool.summary(reports)
