#!/usr/bin/env python3
"""Copy all LeagueLedger data from MySQL into PostgreSQL (issue #183).

    SOURCE_DATABASE_URL=mysql+pymysql://user:pass@mysql:3306/leagueledger \\
    TARGET_DATABASE_URL=postgresql://user:pass@pg-rw:5432/leagueledger \\
    python -m app.tools.mysql_to_postgres [--truncate] [--batch-size 500]

The URLs can also be passed as ``--source`` / ``--target``, but environment
variables keep passwords out of the process list and shell history.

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
the source, left over from very old releases, are skipped and listed). Then
every PostgreSQL sequence is set so that the next id is ``max(id) + 1``. After
the commit the row count of every table is compared between source and
target; any difference makes the tool exit non-zero.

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

from sqlalchemy import Table, create_engine, func, inspect, select, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import DBAPIError, IntegrityError

logger = logging.getLogger("app.tools.mysql_to_postgres")

VERSION_TABLE = "alembic_version"
DEFAULT_BATCH_SIZE = 500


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
    if non_empty != {"leagues"} or counts["leagues"] != 1:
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


def copy_database(source: Engine, target: Engine, *, truncate: bool = False,
                  batch_size: int = DEFAULT_BATCH_SIZE, replica_role: bool = False) -> list:
    """Copy every model table from ``source`` to ``target``. Returns the per-table reports."""
    metadata = _models_metadata()
    tables = list(metadata.sorted_tables)  # parents before children

    with source.connect() as src, target.connect() as dst:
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
                    source_columns = {c["name"] for c in inspect(src).get_columns(table.name)}
                    target_columns = {c["name"] for c in target_inspector.get_columns(table.name)}
                    columns = [c for c in table.columns if c.name in source_columns and c.name in target_columns]
                    report.skipped_source_columns = sorted(source_columns - {c.name for c in table.columns})
                    report.missing_source_columns = sorted(
                        c.name for c in table.columns if c.name not in source_columns)
                    query = select(*columns).order_by(*table.primary_key.columns)
                    result = src.execution_options(stream_results=True, yield_per=batch_size).execute(query)
                    insert = table.insert()
                    for batch in result.partitions(batch_size):
                        rows = [dict(row._mapping) for row in batch]
                        try:
                            dst.execute(insert, rows)
                        except IntegrityError as exc:
                            raise CopyRefused(
                                f"Integrity error while copying {table.name} (constraint "
                                f"{_constraint_name(exc) or 'unknown'}): the source has rows that break a "
                                "foreign key or unique constraint. Nothing was written."
                            ) from None
                        report.copied_rows += len(rows)
                    result.close()
                    report.source_rows = _count(src, table)
                    logger.debug("%-28s %6d rows", table.name, report.copied_rows)

                if target.dialect.name == "postgresql":
                    reset = _reset_sequences(dst, tables)
                    logger.info("Reset %d sequences to max(id) + 1", len(reset))
            src.rollback()
        except DBAPIError as exc:
            # Never print the statement parameters (row data).
            raise CopyRefused(f"Copy failed: {exc.__class__.__name__} "
                              f"({type(exc.orig).__name__ if exc.orig else 'no driver error'}). "
                              "Nothing was written.") from None

        for report in reports:
            report.target_rows = _count(dst, metadata.tables[report.name])
            report.source_rows = _count(src, metadata.tables[report.name]) if report.name in source_tables else 0
        return reports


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
    if target.dialect.name != "postgresql":
        logger.warning("Target is %s, not PostgreSQL: sequences are not reset", target.dialect.name)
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
