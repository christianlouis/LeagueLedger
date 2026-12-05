"""Align databases from before Alembic with the models: missing indexes, FKs, unique constraint.

Revision ID: 0003_align_legacy_schema
Revises: 0002_user_language
Create Date: 2026-12-05

Production was built long before Alembic. Several columns were added back then
by plain ``ALTER TABLE ... ADD COLUMN`` without the index, foreign key or unique
constraint the models declare. When production was stamped at
``0001_baseline``, ``app.migrate`` logged exactly these differences. This
revision adds what is missing:

* indexes ``ix_events_league_id``, ``ix_leagues_pub_id``,
  ``ix_leagues_pub_group_id``, ``ix_qr_codes_league_id``,
  ``ix_qr_sets_league_id``, ``ix_teams_league_id``,
* unique constraint ``_league_team_name_uc`` on ``teams (league_id, name)``,
* foreign keys ``events.league_id``, ``events.quizmaster_id``,
  ``league_quizmasters.created_by``, ``leagues.pub_id``,
  ``leagues.pub_group_id``, ``qr_codes.league_id``, ``qr_sets.league_id``,
  ``teams.league_id``.

Everything is inspected first and only created when it is missing, so on a
database built by ``0001_baseline`` (or ``create_all``) this is a no-op.

Data is never deleted:

* Rows pointing to a row that does not exist ("orphans") would make the
  foreign key fail. For ``leagues.pub_id`` / ``leagues.pub_group_id`` the key is
  ``ON DELETE SET NULL``, so the dangling values are set to NULL (exactly what
  the database would have done) and the key is added. For every other key a
  WARNING with the count and sample ids is logged and that key is skipped; it
  stays for a manual cleanup and a later revision.
* Duplicate ``(league_id, name)`` teams: a WARNING lists them and the unique
  constraint is skipped.

Names: indexes and the unique constraint get the names the models produce
(Alembic compares those by name). Foreign keys are created without a name, as
``0001_baseline`` does, so MySQL names them ``<table>_ibfk_N``; Alembic compares
foreign keys by columns and target, not by name. MySQL needs an index for every
foreign key: the model index is created first, and for a column without a model
index an index named after the column is created, the same name MySQL gives the
implicit index in ``CREATE TABLE``.

SQLite (unit tests) cannot add foreign keys or constraints with ALTER; there
only the indexes are created. Forward-only, like the baseline.
"""
import logging
from collections.abc import Sequence
from dataclasses import dataclass

import sqlalchemy as sa
from alembic import op

revision: str = '0003_align_legacy_schema'
down_revision: str | Sequence[str] | None = '0002_user_language'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

logger = logging.getLogger("app.migrate")

SAMPLE_SIZE = 20


@dataclass(frozen=True)
class IndexSpec:
    table: str
    name: str
    columns: tuple


@dataclass(frozen=True)
class UniqueSpec:
    table: str
    name: str
    columns: tuple


@dataclass(frozen=True)
class ForeignKeySpec:
    table: str
    column: str
    referred_table: str
    referred_column: str = "id"
    ondelete: str | None = None

    @property
    def label(self) -> str:
        return f"{self.table}.{self.column} -> {self.referred_table}.{self.referred_column}"

    @property
    def nulls_orphans(self) -> bool:
        """ON DELETE SET NULL: dangling values may be set to NULL before adding the key."""
        return (self.ondelete or "").upper() == "SET NULL"


INDEXES = (
    IndexSpec("events", "ix_events_league_id", ("league_id",)),
    IndexSpec("leagues", "ix_leagues_pub_group_id", ("pub_group_id",)),
    IndexSpec("leagues", "ix_leagues_pub_id", ("pub_id",)),
    IndexSpec("qr_codes", "ix_qr_codes_league_id", ("league_id",)),
    IndexSpec("qr_sets", "ix_qr_sets_league_id", ("league_id",)),
    IndexSpec("teams", "ix_teams_league_id", ("league_id",)),
)

UNIQUES = (
    UniqueSpec("teams", "_league_team_name_uc", ("league_id", "name")),
)

FOREIGN_KEYS = (
    ForeignKeySpec("events", "league_id", "leagues"),
    ForeignKeySpec("events", "quizmaster_id", "users"),
    ForeignKeySpec("league_quizmasters", "created_by", "users"),
    ForeignKeySpec("leagues", "pub_id", "pubs", ondelete="SET NULL"),
    ForeignKeySpec("leagues", "pub_group_id", "pub_groups", ondelete="SET NULL"),
    ForeignKeySpec("qr_codes", "league_id", "leagues"),
    ForeignKeySpec("qr_sets", "league_id", "leagues"),
    ForeignKeySpec("teams", "league_id", "leagues"),
)

# What to do about a missing foreign key.
CREATE = "create"
NULL_ORPHANS_THEN_CREATE = "null_orphans_then_create"
SKIP_ORPHANS = "skip_orphans"


# --- decisions (pure, unit-tested) -------------------------------------------

def index_missing(existing_indexes: list, spec) -> bool:
    """True if no index (or unique constraint) called ``spec.name`` exists."""
    return spec.name not in {i["name"] for i in existing_indexes}


def unique_missing(existing_indexes: list, existing_uniques: list, spec: UniqueSpec) -> bool:
    names = {i["name"] for i in existing_indexes if i.get("unique")} | {u["name"] for u in existing_uniques}
    return spec.name not in names


def fk_present(existing_fks: list, spec: ForeignKeySpec) -> bool:
    """Same columns and target, whatever the constraint is called."""
    return any(
        tuple(fk["constrained_columns"]) == (spec.column,)
        and fk["referred_table"] == spec.referred_table
        and tuple(fk["referred_columns"]) == (spec.referred_column,)
        for fk in existing_fks
    )


def has_leading_index(existing_indexes: list, column: str) -> bool:
    """An index MySQL can use for a foreign key on ``column`` (column first)."""
    return any(list(i["column_names"])[:1] == [column] for i in existing_indexes)


def fk_plan(spec: ForeignKeySpec, orphan_count: int) -> str:
    if orphan_count == 0:
        return CREATE
    if spec.nulls_orphans:
        return NULL_ORPHANS_THEN_CREATE
    return SKIP_ORPHANS


# --- database queries -----------------------------------------------------------

def _q(bind, name: str) -> str:
    return bind.dialect.identifier_preparer.quote(name)


def _orphan_where(bind, spec: ForeignKeySpec) -> str:
    col, ref, ref_col = _q(bind, spec.column), _q(bind, spec.referred_table), _q(bind, spec.referred_column)
    return f"{col} IS NOT NULL AND {col} NOT IN (SELECT {ref_col} FROM {ref})"


def orphan_count(bind, spec: ForeignKeySpec) -> int:
    sql = f"SELECT COUNT(*) FROM {_q(bind, spec.table)} WHERE {_orphan_where(bind, spec)}"
    return bind.execute(sa.text(sql)).scalar() or 0


def orphan_values(bind, spec: ForeignKeySpec, limit: int = SAMPLE_SIZE) -> list:
    col = _q(bind, spec.column)
    sql = (
        f"SELECT DISTINCT {col} FROM {_q(bind, spec.table)} WHERE {_orphan_where(bind, spec)} "
        f"ORDER BY {col} LIMIT {int(limit)}"
    )
    return list(bind.execute(sa.text(sql)).scalars())


def null_orphans(bind, spec: ForeignKeySpec) -> int:
    col = _q(bind, spec.column)
    sql = f"UPDATE {_q(bind, spec.table)} SET {col} = NULL WHERE {_orphan_where(bind, spec)}"
    return bind.execute(sa.text(sql)).rowcount


def duplicate_groups(bind, spec: UniqueSpec, limit: int = SAMPLE_SIZE) -> list:
    """Groups that would violate the unique constraint, as (values..., count).

    Rows with a NULL in any column never collide in a unique index.
    """
    cols = ", ".join(_q(bind, c) for c in spec.columns)
    not_null = " AND ".join(f"{_q(bind, c)} IS NOT NULL" for c in spec.columns)
    sql = (
        f"SELECT {cols}, COUNT(*) FROM {_q(bind, spec.table)} WHERE {not_null} "
        f"GROUP BY {cols} HAVING COUNT(*) > 1 ORDER BY {cols} LIMIT {int(limit)}"
    )
    return [tuple(row) for row in bind.execute(sa.text(sql))]


def duplicate_group_count(bind, spec: UniqueSpec) -> int:
    cols = ", ".join(_q(bind, c) for c in spec.columns)
    not_null = " AND ".join(f"{_q(bind, c)} IS NOT NULL" for c in spec.columns)
    sql = (
        f"SELECT COUNT(*) FROM (SELECT {cols} FROM {_q(bind, spec.table)} WHERE {not_null} "
        f"GROUP BY {cols} HAVING COUNT(*) > 1) AS dup"
    )
    return bind.execute(sa.text(sql)).scalar() or 0


# --- the migration ----------------------------------------------------------------

def align(bind, ops, can_alter_constraints: bool) -> dict:
    """Create the missing indexes, unique constraint and foreign keys.

    ``ops`` is Alembic's operations object. Returns what was done (for tests
    and logs): {"indexes": [...], "uniques": [...], "fks": [...],
    "skipped": [...], "nulled": {label: rows}}.
    """
    done = {"indexes": [], "uniques": [], "fks": [], "skipped": [], "nulled": {}}

    def inspector():
        return sa.inspect(bind)  # fresh each time: the inspector caches, DDL below changes things

    tables = set(inspector().get_table_names())

    for spec in INDEXES:
        if spec.table in tables and index_missing(inspector().get_indexes(spec.table), spec):
            logger.info("Creating missing index %s on %s%s", spec.name, spec.table, spec.columns)
            ops.create_index(spec.name, spec.table, list(spec.columns), unique=False)
            done["indexes"].append(spec.name)

    if not can_alter_constraints:
        logger.info("%s cannot add constraints with ALTER; skipping unique constraints and foreign keys",
                    bind.dialect.name)
        return done

    for spec in UNIQUES:
        if spec.table not in tables:
            continue
        insp = inspector()
        if not unique_missing(insp.get_indexes(spec.table), insp.get_unique_constraints(spec.table), spec):
            continue
        groups = duplicate_group_count(bind, spec)
        if groups:
            sample = "; ".join(
                ", ".join(f"{c}={v!r}" for c, v in zip(spec.columns, row[:-1], strict=True)) + f" ({row[-1]}x)"
                for row in duplicate_groups(bind, spec)
            )
            logger.warning(
                "Not adding unique constraint %s on %s%s: %d duplicate group(s), clean up manually: %s",
                spec.name, spec.table, spec.columns, groups, sample,
            )
            done["skipped"].append(spec.name)
            continue
        logger.info("Creating missing unique constraint %s on %s%s", spec.name, spec.table, spec.columns)
        ops.create_unique_constraint(spec.name, spec.table, list(spec.columns))
        done["uniques"].append(spec.name)

    for spec in FOREIGN_KEYS:
        if spec.table not in tables or spec.referred_table not in tables:
            continue
        insp = inspector()
        if fk_present(insp.get_foreign_keys(spec.table), spec):
            continue
        count = orphan_count(bind, spec)
        plan = fk_plan(spec, count)
        if plan == SKIP_ORPHANS:
            logger.warning(
                "Not adding foreign key %s: %d row(s) point to missing %s rows (values %s); "
                "no data was changed, clean up manually",
                spec.label, count, spec.referred_table, orphan_values(bind, spec),
            )
            done["skipped"].append(spec.label)
            continue
        if plan == NULL_ORPHANS_THEN_CREATE:
            values = orphan_values(bind, spec)
            rows = null_orphans(bind, spec)
            logger.warning(
                "%s: %d row(s) pointed to missing %s rows (values %s); set to NULL (ON DELETE SET NULL)",
                spec.label, rows, spec.referred_table, values,
            )
            done["nulled"][spec.label] = rows
        existing_indexes = insp.get_indexes(spec.table)
        if not has_leading_index(existing_indexes, spec.column) and spec.column not in {
            i["name"] for i in existing_indexes
        }:
            # The name MySQL gives the implicit FK index in CREATE TABLE (what 0001_baseline produced).
            logger.info("Creating index %s on %s(%s) for its foreign key", spec.column, spec.table, spec.column)
            ops.create_index(spec.column, spec.table, [spec.column], unique=False)
            done["indexes"].append(f"{spec.table}.{spec.column}")
        logger.info("Creating missing foreign key %s", spec.label)
        ops.create_foreign_key(
            None, spec.table, spec.referred_table, [spec.column], [spec.referred_column], ondelete=spec.ondelete
        )
        done["fks"].append(spec.label)

    return done


def upgrade() -> None:
    if op.get_context().as_sql:
        # `alembic upgrade --sql` is a script for an empty database, where the
        # baseline already creates all of this.
        return
    bind = op.get_bind()
    align(bind, op, can_alter_constraints=bind.dialect.name != "sqlite")


def downgrade() -> None:
    # Forward-only, like the baseline: these indexes and keys belong to the models.
    raise NotImplementedError("0003_align_legacy_schema cannot be downgraded.")
