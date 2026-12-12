# Database migrations (Alembic)

LeagueLedger manages its database schema with [Alembic](https://alembic.sqlalchemy.org/).

**Rule: every schema change goes through an Alembic revision.** No more
`ALTER TABLE` in `app/db_migrations.py` or anywhere else at app startup. That
module is frozen; it only exists for the one-time catch-up of databases that
predate Alembic (see below).

## Layout

| Path | What |
|---|---|
| `alembic.ini` | Alembic config. Holds no database URL. |
| `migrations/env.py` | Reads the database URL from the same environment variables as `app/db.py` (`DATABASE_URL`, or `DB_DRIVER` with `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASS`; MySQL or PostgreSQL, see [PostgreSQL](../deployment/postgresql.md)); `target_metadata = app.models.Base.metadata`. |
| `migrations/versions/` | The revisions. `0001_baseline` is the schema of main `75ef0c8`. |
| `app/migrate.py` | `python -m app.migrate`: the migration step that runs before the app. |

## How it runs

The Docker image runs `python -m app.migrate` and only then starts uvicorn
(`Dockerfile` `CMD`, also `docker-compose.yml`). If the migration fails, the
process exits non-zero and the app does not start. A database lock
(`GET_LOCK` on MySQL, `pg_advisory_lock` on PostgreSQL) makes sure only one pod
migrates at a time.

`app.migrate` handles three cases:

1. **Database managed by Alembic** (`alembic_version` table exists):
   `alembic upgrade head`.
2. **Empty database**: `alembic upgrade head`. The baseline creates every table
   and the default league; newer revisions run on top.
3. **Database from before Alembic** (app tables, but no `alembic_version`):
   create missing baseline tables (like the old `create_all`), run the frozen
   legacy migrations from `app/db_migrations.py` one last time, then
   `alembic stamp 0001_baseline` and `alembic upgrade head`. Remaining
   differences between models and database are logged as warnings and left
   unchanged.

The app's startup event no longer changes the schema of a database that
Alembic manages. If the database is behind the latest revision it logs an
error (run `python -m app.migrate`). Only a database Alembic does not manage
yet is migrated at startup, through the same locked code path.

## Adding a schema change

1. Change the models in `app/models.py`.
2. Start an empty local MySQL 8 (e.g. `docker compose up db`) and bring it to
   the current head, so autogenerate compares against a clean schema and not
   against a database with old drift:

   ```bash
   export DB_HOST=127.0.0.1 DB_PORT=3306 DB_NAME=pubquiz_db DB_USER=pubquiz_user DB_PASS=pubquiz_pass
   python -m app.migrate
   ```

3. Generate the revision. Revisions are numbered `NNNN_short_name`, and the
   revision id is the same string as the file name. Pass the next free
   number with `--rev-id` (at most 32 characters, the width of
   `alembic_version.version_num`) and rename the file, because
   `alembic.ini`'s `file_template` puts the date in front:

   ```bash
   alembic revision --autogenerate --rev-id 0022_team_foo -m "add foo to teams"
   mv migrations/versions/*_0022_team_foo_*.py migrations/versions/0022_team_foo.py
   ```

   Write a docstring like the existing revisions: what changes, that it is
   additive, and how it behaves on a database where the change already
   exists.

4. **Review the generated file.** Autogenerate is a draft, not the truth:
   - Additive only: no `drop_table`, `drop_column`, or renames of columns or
     tables that hold production data. Unknown old tables are already
     ignored by `env.py`; remove any other drop that shows up.
   - New `NOT NULL` columns on existing tables need a `server_default`
     (existing rows), or add them nullable and backfill.
   - Data backfills go into the same revision (`op.execute(...)`), written so
     they are safe to run once.
   - Skip what already exists (look columns, tables and indexes up with
     `sa.inspect(op.get_bind())` first, as every revision since `0002`
     does): a database built by `create_all` in the tests already has them.
   - Check that it also works on SQLite (unit tests): the env uses batch mode.
   - PostgreSQL and MySQL both have to work; CI runs every revision on both.
5. Apply and check:

   ```bash
   python -m app.migrate
   alembic check        # "No new upgrade operations detected."
   python -m pytest -q tests/unit/test_migrate.py
   ```

6. Commit the model change and the revision together.

If two branches add revisions at the same time, Alembic ends up with two heads.
`tests/unit/test_migrate.py` fails on that; rebase and set `down_revision` of
your revision to the other one (or `alembic merge heads`).

## CI

The `migrations-mysql` job in `.github/workflows/python-tests.yml` runs against
MySQL 8.0:

- migrate an empty database, then again (must be a no-op),
- `alembic check` (models and revisions agree),
- the schema from the migrations must match what the old startup produced
  (`create_all` + legacy migrations),
- a pre-Alembic database (built the old way, no `alembic_version`) is stamped
  without any schema change.
- a database with production's drift (indexes, foreign keys and the teams
  unique constraint dropped after the legacy build) is repaired by
  `0003_align_legacy_schema`: afterwards `alembic check` is clean and the
  schema equals the legacy build (foreign key names `<table>_ibfk_N` ignored),
- the same with orphan rows and duplicate teams: the blocked foreign key and
  the unique constraint are skipped with a WARNING, nothing is deleted, the
  migration still succeeds.

The `migrations-postgres` job does the same for PostgreSQL 16 (#183): two
`python -m app.migrate` processes at once on an empty database (advisory
lock), `alembic check`, the `postgres`-marked tests (`tests/unit/test_postgres.py`:
migrations, lock, copy tool from MySQL, case-insensitive lookups), the copy
tool end to end from a seeded MySQL 8, and the view tests against PostgreSQL
(`tests/pg_smoke_plugin.py` points their SQLite engines at fresh PostgreSQL
databases). Locally:

```bash
LL_TEST_POSTGRES_URL=postgresql://postgres@127.0.0.1:5432/postgres python -m pytest -m postgres tests/unit
```

## Legacy drift (0003)

Columns that production got from plain `ALTER TABLE ADD COLUMN` years ago had
no index, foreign key or unique constraint. `0003_align_legacy_schema` adds
them where they are missing (no-op on a database built by the baseline). If
rows point to missing parents, `leagues.pub_id` / `leagues.pub_group_id` are
set to NULL (their keys are `ON DELETE SET NULL`); for every other key the
migration logs `Not adding foreign key ...` with the count and sample values
and skips that key. Duplicate `(league_id, name)` teams skip the unique
constraint the same way. Clean those rows up by hand and add the key in a new
revision.

## Useful commands

```bash
alembic current             # revision of the database
alembic history             # all revisions
alembic upgrade head --sql  # print the SQL instead of running it
```
