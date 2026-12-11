# PostgreSQL and several replicas

LeagueLedger runs on MySQL 8 (the default) or PostgreSQL 14+ (issue #183).
Production moves to PostgreSQL on CloudNativePG (CNPG) so the database is
highly available and the app can run as two or more stateless replicas.

## Configuration

The database comes from the environment (`app/db.py`):

| Variable | Meaning |
| --- | --- |
| `DATABASE_URL` | Complete URL; wins over everything below. `postgresql://…` / `postgres://…` (as CNPG writes it into the `<cluster>-app` secret, key `uri`) use the psycopg 3 driver, `mysql://…` uses PyMySQL. |
| `DB_DRIVER` | `mysql` (default) or `postgresql`, when `DATABASE_URL` is not set. |
| `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASS` | Connection parts. `DB_PORT` defaults to 3306 (MySQL) or 5432 (PostgreSQL). The password may contain any characters. |

With CNPG the simplest is the `uri` key of the generated app secret:

```yaml
env:
  - name: DATABASE_URL
    valueFrom:
      secretKeyRef:
        name: leagueledger-pg-app   # <cluster>-app
        key: uri                    # postgresql://app:…@leagueledger-pg-rw.<ns>:5432/app
```

or `DB_DRIVER=postgresql` with `DB_HOST=leagueledger-pg-rw`, `DB_NAME`,
`DB_USER` and `DB_PASS` from the same secret (keys `dbname`, `username`,
`password`). Always point the app at the `-rw` service.

### Cluster recommendations

* **Locale**: create the cluster with a UTF-8 locale instead of CNPG's default
  `C`, e.g. `bootstrap.initdb.localeCollate: en_US.UTF-8` and
  `localeCType: en_US.UTF-8`. Under `C`, `lower()` only folds ASCII letters
  (a search for "jörg" would not find "Jörg") and names sort with all capitals
  first.
* The app user must own the schema (CNPG's `initdb.owner` does that):
  Alembic creates the tables, and the copy tool uses `TRUNCATE`.

### Differences to MySQL the app takes care of

* MySQL compares strings case-insensitively (collation `*_ci`), PostgreSQL
  does not. Logins, registration checks, password reset, team and user name
  lookups compare `lower(column)` with the lowered input.
* Unique constraints (usernames, e-mails, league names) are case-sensitive on
  PostgreSQL. The app checks for case-insensitive duplicates before inserting.
* `python -m app.migrate` takes a PostgreSQL advisory lock instead of
  MySQL's `GET_LOCK`. The frozen pre-Alembic helpers (`app/db_migrations.py`)
  never run on PostgreSQL: a PostgreSQL database is always created by Alembic
  from empty; one with app tables but no `alembic_version` is refused.

## Several replicas

What makes the app safe to run as two or more pods:

* **Migrations** run in each pod before uvicorn (`Dockerfile`), serialised by
  the database lock (`pg_advisory_lock` / `GET_LOCK`): the first pod migrates,
  the others wait and then find the database at head. The startup data steps
  (system settings row, first admin from `ADMIN_EMAIL`) run under the same
  lock.
* **Sessions** are signed cookies (Starlette `SessionMiddleware`): no server
  state. All pods need the same `SECRET_KEY` (the app refuses to start in
  production without one).
* **Seat plan pictures and venue logos** are stored in the database.
* **Booking housekeeping** (every pod runs it every 5 minutes) uses
  conditional `UPDATE`s, so two pods never confirm the same payment twice.
* **Rate limits** (login, check-in, mails, score sheet scans) are kept in
  memory per pod. With *n* pods a client gets up to *n* times the limit when
  its requests are spread. Accepted: the limits are abuse brakes, not quotas.

**Not stateless yet: profile pictures.** Uploaded profile pictures are written
to `app/static/uploads/profile_pictures/` on local disk
(`app/utils/uploads.py`) and served from there. With several pods a picture
exists only on the pod that received the upload. Until they move into the
database or object storage, either mount one `ReadWriteMany` volume at
`/app/app/static/uploads` in every pod, or accept that new uploads show only
on one pod. OAuth avatars (external URLs) are not affected.

## Cutover runbook: MySQL → PostgreSQL

Data is copied with `python -m app.tools.mysql_to_postgres` (in the app image).
It refuses a target that is not empty, copies every table in one transaction
in foreign-key order with the ids preserved, resets every sequence to
`max(id) + 1` and compares the row counts of every table. It prints table
names and counts only.

1. **Prepare** (no downtime): CNPG cluster up, app secret present. Deploy the
   new image (still on MySQL) and check it is healthy.
2. **Backup**: run the MySQL backup job (see
   [Backup & Recovery](backup-recovery.md)) and wait until it is Healthy.
3. **Stop writes**: scale the app to 0
   (`kubectl -n leagueledger-prod scale deploy/leagueledger --replicas=0`)
   and suspend the night-mail CronJob.
4. **Schema on PostgreSQL**: run once with the PostgreSQL settings, e.g. as a
   Job or `kubectl run` with the app image:

    ```bash
    DATABASE_URL="$PG_URI" python -m app.migrate
    ```

   Check that the MySQL side is at the same revision
   (`alembic current` with the MySQL settings, or the last app log line
   "Database is at revision …").
5. **Copy**, with both URLs from secrets (never on the command line):

    ```bash
    SOURCE_DATABASE_URL="mysql+pymysql://<user>:<pass>@mysql.<ns>:3306/leagueledger" \
    TARGET_DATABASE_URL="$PG_URI" \
    python -m app.tools.mysql_to_postgres
    ```

   Exit code 0 = copied and verified, 1 = refused or failed (target unchanged),
   2 = row counts differ. The summary must end with `TOTAL … ok`. If it stops
   with an integrity error, MySQL holds orphaned rows (a foreign key MySQL
   never had); clean them up in MySQL and run again with `--truncate`, or, as
   the PostgreSQL superuser, copy with `--replica-role` (foreign keys not
   checked during the copy).
6. **Spot check**: compare a few numbers in both databases, e.g.
   `SELECT COUNT(*) FROM event_results` and the newest `events.id`.
7. **Switch**: set `DATABASE_URL` (or `DB_DRIVER=postgresql` + `DB_*`) in the
   deployment, scale to 1, check `/healthz` and log in, then scale to 2+
   (spread across nodes with a topology spread constraint / pod anti-affinity
   and a PodDisruptionBudget). Re-enable the night-mail CronJob with the same
   database settings.
8. **Backups**: CNPG backups (Barman object store / scheduled backups) replace
   the MySQL dump job for this app; run a restore drill.

**Rollback**: until anything was written on PostgreSQL, switch the env back to
MySQL and scale up: MySQL is unchanged. After that, the PostgreSQL data would
have to be copied back by hand, so decide within the maintenance window.

The copy can be rehearsed any time against a scratch PostgreSQL database while
production keeps running (the source is only read); use `--truncate` to repeat
it.
