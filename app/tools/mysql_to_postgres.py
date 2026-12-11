#!/usr/bin/env python3
"""Copy all LeagueLedger data from MySQL into PostgreSQL (issue #183).

    SOURCE_DATABASE_URL=mysql+pymysql://user:pass@mysql:3306/leagueledger \\
    TARGET_DATABASE_URL=postgresql://user:pass@pg-rw:5432/leagueledger \\
    python -m app.tools.mysql_to_postgres [--truncate] [--batch-size 500]

The URLs can also be passed as ``--source`` / ``--target``, but environment
variables keep passwords out of the process list and shell history.

Refused before anything is read or written:

* a source that is not MySQL or a target that is not PostgreSQL (swapped
  ``SOURCE_``/``TARGET_DATABASE_URL`` would otherwise empty production);
* source and target on the same host, port and database;
* a source without a single row in any app table (wrong database).

Before the copy:

* the target must already have the schema: ``python -m app.migrate`` against
  it (``DATABASE_URL=<target>``) creates it with Alembic;
* source and target must be at the same Alembic revision (run
  ``python -m app.migrate`` against the source first if it is behind);
* the target must be empty. A freshly migrated database counts as empty (the
  only row there is the ``default`` league the baseline revision seeds, which
  is replaced by the source's). Anything else is refused unless
  ``--truncate`` is given, which empties every app table of the target first.

The copy runs in **one transaction** on the target: tables in foreign-key
order, ids preserved, every column the models know (columns that only exist in
the source, left over from very old releases, are skipped and listed). Tables
with binary columns (seat plan pictures, logos) go in batches of
``BINARY_BATCH_SIZE`` rows to bound memory. A SQL NULL in a JSON column stays
SQL NULL (not the JSON value ``null``). Then every PostgreSQL sequence is set
so that the next id is ``max(id) + 1``.

The source is read in one REPEATABLE READ transaction: its row counts are taken
in the same snapshot as the copied rows, so a rehearsal against a running
production database verifies cleanly. After the commit the target's row count
of every table is compared with them; any difference makes the tool exit
non-zero. Errors name the table, SQLSTATE and constraint, never row values.

Output is table names and counts only: never row data, never the URLs'
passwords. Exit codes: 0 copied and verified, 1 refused or failed (target
unchanged), 2 copied but the verification found differences.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from dataclasses import dataclass, field

from sqlalchemy import JSON, LargeBinary, Table, bindparam, create_engine, func, inspect, select, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import DBAPIError, IntegrityError

logger = logging.getLogger("app.tools.mysql_to_postgres")

VERSION_TABLE = "alembic_version"
DEFAULT_BATCH_SIZE = 500
# Rows per batch for tables with LargeBinary columns (pictures up to 16 MiB).
BINARY_BATCH_SIZE = 5
DEFAULT_PORTS = {"mysql": 3306, "postgresql": 5432}


class CopyRefused(RuntimeError):
    """A precondition does not hold; nothing was written."""


@dataclass
class TableReport:
    name: str
    source_rows: int = 0
    copied_rows: int = 0
    target_rows: int | None = None
    skipped_source_columns: list = field(default_factory=list)
    missing_source_columns: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.target_rows == self.source_rows == self.copied_rows


def _engine(url: str) -> Engine:
    from app.db import normalize_url

    # hide_parameters: a failing INSERT must not print row data.
    return create_engine(normalize_url(url), hide_parameters=True, pool_pre_ping=True)


def _models_metadata():
    from app.models import Base

    return Base.metadata


def _revision(conn: Connection) -> str | None:
    if VERSION_TABLE not in inspect(conn).get_table_names():
        return None
    return conn.execute(text(f"SELECT version_num FROM {VERSION_TABLE}")).scalar()


def _count(conn: Connection, table: Table) -> int:
    return conn.execute(select(func.count()).select_from(table)).scalar() or 0


def _is_fresh_seed(conn: Connection, tables: list, counts: dict) -> bool:
    """Only the ``default`` league that 0001_baseline inserts?"""
    non_empty = {name for name, n in counts.items() if n}
    if non_empty != {"leagues"} or counts.get("leagues") != 1:
        return False
    leagues = next(t for t in tables if t.name == "leagues")
    return conn.execute(select(leagues.c.slug)).scalar() == "default"


def _reset_sequences(conn: Connection, tables: list) -> list:
    """PostgreSQL: next id of every serial/identity column = max(id) + 1."""
    reset = []
    for table in tables:
        for column in table.primary_key.columns:
            sequence = conn.execute(
                text("SELECT pg_get_serial_sequence(:table, :column)"),
                {"table": table.name, "column": column.name},
            ).scalar()
            if not sequence:
                continue
            next_id = (conn.execute(select(func.max(column))).scalar() or 0) + 1
            conn.execute(text("SELECT setval(CAST(:seq AS regclass), :value, false)"),
                         {"seq": sequence, "value": next_id})
            reset.append((table.name, next_id))
    return reset


def _constraint_name(exc: DBAPIError) -> str | None:
    diag = getattr(getattr(exc, "orig", None), "diag", None)
    return getattr(diag, "constraint_name", None)


def _sqlstate(exc: DBAPIError) -> str:
    """SQLSTATE (psycopg) or error number (PyMySQL) of a driver error; never its message."""
    orig = getattr(exc, "orig", None)
    code = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    if not code and getattr(orig, "args", None) and isinstance(orig.args[0], int):
        code = orig.args[0]
    return str(code) if code else "unknown"


def _table_error(table: str, exc: BaseException) -> CopyRefused:
    """A per-table failure as a CopyRefused: table, error class, SQLSTATE and constraint, never row data."""
    if isinstance(exc, IntegrityError):
        return CopyRefused(
            f"Integrity error while copying {table} (SQLSTATE {_sqlstate(exc)}, constraint "
            f"{_constraint_name(exc) or 'unknown'}): the source has rows that break a foreign key or "
            "unique constraint. Nothing was written."
        )
    if isinstance(exc, DBAPIError):
        orig = type(exc.orig).__name__ if exc.orig is not None else "no driver error"
        constraint = _constraint_name(exc)
        return CopyRefused(
            f"Copy of table {table} failed: {exc.__class__.__name__} ({orig}, SQLSTATE {_sqlstate(exc)}"
            + (f", constraint {constraint}" if constraint else "") + "). Nothing was written."
        )
    # Anything else (type conversion, encoding, memory): the class name only,
    # its message may quote a value.
    return CopyRefused(f"Copy of table {table} failed: {exc.__class__.__name__}. Nothing was written.")


_LOCAL_HOSTS = {"", "localhost", "127.0.0.1", "::1"}


def _location(engine: Engine) -> tuple:
    """(host, port, database) of an engine, comparable across drivers."""
    url = engine.url
    host = (url.host or "").lower().rstrip(".")
    if host in _LOCAL_HOSTS:
        host = "localhost"
    port = url.port or DEFAULT_PORTS.get(url.get_backend_name())
    database = url.database or ""
    if url.get_backend_name() == "sqlite" and database not in ("", ":memory:"):
        database = os.path.realpath(database)
    return host, port, database


def check_endpoints(source: Engine, target: Engine, *, require_mysql_to_postgres: bool = True) -> None:
    """Refuse swapped or identical URLs before anything is read or written."""
    if _location(source) == _location(target):
        raise CopyRefused("Source and target are the same database (same host, port and database name).")
    if require_mysql_to_postgres and (source.dialect.name, target.dialect.name) != ("mysql", "postgresql"):
        raise CopyRefused(
            f"Source must be MySQL and target PostgreSQL (got source {source.dialect.name}, "
            f"target {target.dialect.name}). Are SOURCE_DATABASE_URL and TARGET_DATABASE_URL swapped?"
        )


def _batch_size(table: Table, batch_size: int) -> int:
    """Tables with binary columns (seat plan pictures, logos: up to 16 MiB each) in small batches."""
    if any(isinstance(c.type, LargeBinary) for c in table.columns):
        return min(batch_size, BINARY_BATCH_SIZE)
    return batch_size


def _insert_for(table: Table, columns: list):
    """INSERT for ``columns``; JSON columns bind ``None`` as SQL NULL.

    SQLAlchemy's JSON type writes Python ``None`` as the JSON value ``null``
    by default; a SQL NULL in the source must stay SQL NULL (``IS NULL``).
    """
    json_columns = {c.name for c in columns if isinstance(c.type, JSON)}
    if not json_columns:
        return table.insert(), None
    # Own parameter names: a bindparam named like its column is reserved by SQLAlchemy.
    keys = {c.name: f"p_{i}" for i, c in enumerate(columns)}
    values = {
        c.name: bindparam(keys[c.name], type_=JSON(none_as_null=True) if c.name in json_columns else c.type)
        for c in columns
    }
    return table.insert().values(values), keys


def _source_connection(source: Engine) -> Connection:
    """Source connection whose reads all see one snapshot.

    MySQL: one REPEATABLE READ transaction; every table is counted at the start,
    which fixes the snapshot, so the copy and the counts match even while the
    application keeps writing (rehearsal against running production).
    """
    conn = source.connect()
    if source.dialect.name in ("mysql", "postgresql"):
        conn = conn.execution_options(isolation_level="REPEATABLE READ")
    return conn


def copy_database(source: Engine, target: Engine, *, truncate: bool = False,
                  batch_size: int = DEFAULT_BATCH_SIZE, replica_role: bool = False,
                  require_mysql_to_postgres: bool = True) -> list:
    """Copy every model table from ``source`` to ``target``. Returns the per-table reports.

    ``require_mysql_to_postgres=False`` lets the tests copy between SQLite files.
    """
    check_endpoints(source, target, require_mysql_to_postgres=require_mysql_to_postgres)
    metadata = _models_metadata()
    tables = list(metadata.sorted_tables)  # parents before children

    with _source_connection(source) as src, target.connect() as dst:
        source_tables = set(inspect(src).get_table_names())
        target_inspector = inspect(dst)
        target_tables = set(target_inspector.get_table_names())

        source_revision, target_revision = _revision(src), _revision(dst)
        if target_revision is None:
            raise CopyRefused("Target has no Alembic schema. Run `python -m app.migrate` against it first.")
        if source_revision != target_revision:
            raise CopyRefused(
                f"Alembic revisions differ (source {source_revision}, target {target_revision}). "
                "Bring both to the same revision with `python -m app.migrate` first."
            )
        missing_in_target = [t.name for t in tables if t.name not in target_tables]
        if missing_in_target:
            raise CopyRefused(f"Target lacks tables: {', '.join(missing_in_target)}")

        ignored = sorted(source_tables - set(metadata.tables) - {VERSION_TABLE})
        if ignored:
            logger.warning("Source tables the app no longer uses, not copied: %s", ", ".join(ignored))

        # Counted in the source snapshot that the copy reads, too.
        source_counts = {t.name: _count(src, t) for t in tables if t.name in source_tables}
        if not any(source_counts.values()) or _is_fresh_seed(src, tables, source_counts):
            raise CopyRefused("Source has no rows in any app table (at most the seeded default league). "
                              "Wrong source database?")

        target_counts = {t.name: _count(dst, t) for t in tables}
        dst.rollback()
        if any(target_counts.values()):
            if truncate:
                logger.info("--truncate: emptying %d target tables", len(tables))
            elif _is_fresh_seed(dst, tables, target_counts):
                logger.info("Target is freshly migrated; replacing the seeded default league")
                truncate = True
            else:
                busy = ", ".join(f"{name}={n}" for name, n in target_counts.items() if n)
                raise CopyRefused(f"Target is not empty ({busy}). Use --truncate to replace its data.")
            dst.rollback()

        reports = []
        try:
            with dst.begin():
                if replica_role and target.dialect.name == "postgresql":
                    # Superuser only: foreign keys are not checked during the copy.
                    dst.execute(text("SET LOCAL session_replication_role = replica"))
                if truncate:
                    if target.dialect.name == "postgresql":
                        names = ", ".join(dst.dialect.identifier_preparer.quote(t.name) for t in tables)
                        dst.execute(text(f"TRUNCATE {names} RESTART IDENTITY CASCADE"))
                    else:
                        for table in reversed(tables):
                            dst.execute(table.delete())

                for table in tables:
                    report = TableReport(table.name)
                    reports.append(report)
                    if table.name not in source_tables:
                        logger.warning("Table %s does not exist in the source; left empty", table.name)
                        continue
                    report.source_rows = source_counts[table.name]
                    try:
                        _copy_table(src, dst, table, target_inspector, report, _batch_size(table, batch_size))
                    except CopyRefused:
                        raise
                    except Exception as exc:
                        raise _table_error(table.name, exc) from None
                    logger.debug("%-28s %6d rows", table.name, report.copied_rows)

                if target.dialect.name == "postgresql":
                    reset = _reset_sequences(dst, tables)
                    logger.info("Reset %d sequences to max(id) + 1", len(reset))
            src.rollback()
        except DBAPIError as exc:
            # Never print the statement parameters (row data).
            raise CopyRefused(f"Copy failed: {exc.__class__.__name__} "
                              f"({type(exc.orig).__name__ if exc.orig else 'no driver error'}, "
                              f"SQLSTATE {_sqlstate(exc)}). Nothing was written.") from None

        for report in reports:
            report.target_rows = _count(dst, metadata.tables[report.name])
        return reports


def _copy_table(src: Connection, dst: Connection, table: Table, target_inspector, report: TableReport,
                batch_size: int) -> None:
    source_columns = {c["name"] for c in inspect(src).get_columns(table.name)}
    target_columns = {c["name"] for c in target_inspector.get_columns(table.name)}
    columns = [c for c in table.columns if c.name in source_columns and c.name in target_columns]
    report.skipped_source_columns = sorted(source_columns - {c.name for c in table.columns})
    report.missing_source_columns = sorted(c.name for c in table.columns if c.name not in source_columns)
    insert, keys = _insert_for(table, columns)
    query = select(*columns).order_by(*table.primary_key.columns)
    result = src.execution_options(stream_results=True, yield_per=batch_size).execute(query)
    try:
        for batch in result.partitions(batch_size):
            rows = [dict(row._mapping) for row in batch]
            if keys:
                rows = [{keys[name]: value for name, value in row.items()} for row in rows]
            dst.execute(insert, rows)
            report.copied_rows += len(rows)
    finally:
        result.close()


def summary(reports: list) -> str:
    width = max([len(r.name) for r in reports] + [5])
    lines = [f"{'table'.ljust(width)}  {'source':>8}  {'copied':>8}  {'target':>8}  status"]
    for r in reports:
        lines.append(f"{r.name.ljust(width)}  {r.source_rows:>8}  {r.copied_rows:>8}  "
                     f"{(r.target_rows if r.target_rows is not None else -1):>8}  {'ok' if r.ok else 'MISMATCH'}")
        if r.skipped_source_columns:
            lines.append(f"{'':{width}}  source-only columns not copied: {', '.join(r.skipped_source_columns)}")
        if r.missing_source_columns:
            lines.append(f"{'':{width}}  columns missing in source (left at default): "
                         f"{', '.join(r.missing_source_columns)}")
    total_source = sum(r.source_rows for r in reports)
    total_target = sum(r.target_rows or 0 for r in reports)
    lines.append(f"{'TOTAL'.ljust(width)}  {total_source:>8}  {sum(r.copied_rows for r in reports):>8}  "
                 f"{total_target:>8}  {'ok' if all(r.ok for r in reports) else 'MISMATCH'}")
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Copy LeagueLedger data from MySQL into PostgreSQL.")
    parser.add_argument("--source", default=os.environ.get("SOURCE_DATABASE_URL"),
                        help="source URL (default: $SOURCE_DATABASE_URL)")
    parser.add_argument("--target", default=os.environ.get("TARGET_DATABASE_URL"),
                        help="target URL (default: $TARGET_DATABASE_URL)")
    parser.add_argument("--truncate", action="store_true", help="empty a non-empty target first")
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    parser.add_argument("--replica-role", action="store_true",
                        help="PostgreSQL superuser only: skip foreign key checks during the copy "
                             "(session_replication_role = replica), e.g. for orphaned rows")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    if not args.source or not args.target:
        parser.error("source and target URLs are required (--source/--target or SOURCE_/TARGET_DATABASE_URL)")
    source, target = _engine(args.source), _engine(args.target)
    try:
        reports = copy_database(source, target, truncate=args.truncate, batch_size=args.batch_size,
                                replica_role=args.replica_role)
    except CopyRefused as exc:
        logger.error("%s", exc)
        return 1
    finally:
        source.dispose()
        target.dispose()
    print(summary(reports))
    if not all(r.ok for r in reports):
        logger.error("Row counts differ between source and target")
        return 2
    logger.info("Copy verified: %d tables, %d rows", len(reports), sum(r.target_rows or 0 for r in reports))
    return 0


if __name__ == "__main__":
    sys.exit(main())
