# Backup & Recovery

## What to back up

| What | Where | How |
| --- | --- | --- |
| **Database** | PostgreSQL or MySQL | Logical dump (`pg_dump` / `mysqldump`) at least daily, or your database operator's backups |
| **Upload folder** | `/app/app/static/uploads` (profile pictures) | Volume snapshot or file backup |
| **Configuration and secrets** | Your env file / secret store | Keep a copy of `SECRET_KEY` and the webhook, wallet and OAuth secrets |

Everything else (seat plan pictures, venue logos, audit log, API keys, MCP
tokens, webhook and mail delivery logs) is in the database. The container
image holds no state.

`SECRET_KEY` matters for a restore: with a different key everybody is logged
out, unsubscribe links in sent mails stop working, wallet passes no longer
update and MCP connections must be re-approved.

## Taking a backup

PostgreSQL:

```bash
pg_dump --format=custom --no-owner "$DATABASE_URL" > leagueledger-$(date +%F).dump
sha256sum leagueledger-$(date +%F).dump > leagueledger-$(date +%F).dump.sha256
```

`pg_dump` expects a plain `postgresql://` URL, which is the form LeagueLedger
accepts too.

MySQL 8:

```bash
mysqldump --single-transaction --routines -h <host> -u <user> -p <database> > leagueledger-$(date +%F).sql
```

With the production compose example from [Docker Deployment](docker.md):

```bash
docker compose exec -T db pg_dump --format=custom -U leagueledger leagueledger > leagueledger-$(date +%F).dump
```

Recommendations:

* Run the backup on a schedule (cron, a Kubernetes `CronJob`, or the backup
  feature of your database operator) and copy the dump plus its checksum to
  storage outside the server or cluster.
* Keep several generations (e.g. 7 daily, 4 weekly).
* **Before every deploy with a schema change**, take an extra backup and wait
  until it has finished. Migrations only move forward; there is no automatic
  downgrade.

## Restore drill

Test the backups regularly, ideally automatically (e.g. weekly):

1. Fetch the newest dump and verify its checksum.
2. Restore it into a throwaway database (a temporary container is enough; the
   live database is never touched).
3. Count tables and rows (users, leagues, teams, events, event_results,
   event_players, pubs, `alembic_version`) and fail if the schema or the core
   data is missing.

Alert on a failed drill the same way as on a failed backup.

## Restoring production

1. Stop everything that writes: scale the app to 0 replicas (or
   `docker compose stop app jobs`) and pause the scheduled jobs.
2. Verify the dump's checksum.
3. Restore into an empty database:

    ```bash
    # PostgreSQL
    pg_restore --clean --if-exists --no-owner -d "$DATABASE_URL" leagueledger-<date>.dump
    # MySQL
    mysql -h <host> -u <user> -p <database> < leagueledger-<date>.sql
    ```

4. Restore the upload folder if it was lost.
5. Start the app with the **same `SECRET_KEY`**. On start, `python -m app.migrate`
   brings the schema to the current Alembic head if the dump is older. Check
   `/healthz` and sign in, then resume the scheduled jobs.

Moving from MySQL to PostgreSQL is not a backup/restore: use the copy tool
described in [PostgreSQL & Replicas](postgresql.md#cutover-runbook-mysql-postgresql).
For the development stack see the dump commands in
[Docker Deployment](docker.md#the-development-stack-docker-composeyml).
