"""PostgreSQL: case-insensitive unique indexes (#183).

Revision ID: 0015_pg_case_insensitive_unique
Revises: 0014_admin_audit
Create Date: 2026-12-11

MySQL's ``*_ci`` collations make the unique constraints on user names,
e-mails, league/pub/group names and team/season names (per league)
case-insensitive: "Quizzy" and "quizzy" cannot both exist. PostgreSQL compares
case-sensitively, so on PostgreSQL only this revision adds a unique index on
``lower(column)`` next to each of those constraints. The app already checks
for such duplicates before inserting; the index closes the race between two
replicas.

Slugs need none: they are generated and validated lower-case.

MySQL and SQLite: no-op (MySQL already behaves like this). The indexes are
not part of ``app.models`` (they are PostgreSQL-only expressions), so
autogenerate ignores every index whose name starts with ``uq_ci_``
(``migrations/env.py`` / ``app.migrate.include_object``).

If an existing PostgreSQL database already holds case-insensitive duplicates,
the revision stops before creating anything and names the table and column
(never the values); merge or rename the rows, then migrate again.
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0015_pg_case_insensitive_unique'
down_revision: str | Sequence[str] | None = '0014_admin_audit'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# (index name, table, scope columns, column compared without case)
INDEXES = (
    ("uq_ci_users_username", "users", (), "username"),
    ("uq_ci_users_email", "users", (), "email"),
    ("uq_ci_leagues_name", "leagues", (), "name"),
    ("uq_ci_pubs_name", "pubs", (), "name"),
    ("uq_ci_pub_groups_name", "pub_groups", (), "name"),
    ("uq_ci_teams_league_name", "teams", ("league_id",), "name"),
    ("uq_ci_seasons_league_name", "seasons", ("league_id",), "name"),
)


def _existing_indexes(bind, table: str) -> set:
    return {row[0] for row in bind.execute(
        sa.text("SELECT indexname FROM pg_indexes WHERE schemaname = current_schema() AND tablename = :t"),
        {"t": table},
    )}


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    for _name, table, scope, column in INDEXES:
        group = ", ".join([*scope, f"lower({column})"])
        duplicate = bind.execute(sa.text(
            f"SELECT 1 FROM {table} GROUP BY {group} HAVING COUNT(*) > 1 LIMIT 1"  # noqa: S608 - constants
        )).first()
        if duplicate:
            raise RuntimeError(
                f"{table}.{column} has values that differ only in upper/lower case"
                + (f" (within the same {', '.join(scope)})" if scope else "")
                + "; resolve them before migrating (see docs/deployment/postgresql.md)."
            )
    for name, table, scope, column in INDEXES:
        if name in _existing_indexes(bind, table):
            continue
        op.create_index(name, table, [*scope, sa.text(f"lower({column})")], unique=True)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    for name, table, _scope, _column in INDEXES:
        if name in _existing_indexes(bind, table):
            op.drop_index(name, table_name=table)
