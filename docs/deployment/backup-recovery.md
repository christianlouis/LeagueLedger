# Backup & Recovery

The database holds all LeagueLedger data. The only other state is the upload
folder (`/app/app/static/uploads`, profile pictures); back it up with your
volume backups. The examples below use MySQL and Kubernetes; for PostgreSQL see
[PostgreSQL & Replicas](postgresql.md).

## Daily backup

Run a logical backup of the database at least once a day, for example as a
Kubernetes `CronJob`:

- `mysqldump --single-transaction` of the LeagueLedger database (run inside or
  next to the MySQL pod), or `pg_dump` for PostgreSQL;
- upload the dump together with a SHA-256 checksum to object storage outside
  the cluster, e.g. `s3://<your-bucket>/<prefix>/<timestamp>.sql` and
  `<timestamp>.sql.sha256`;
- keep several generations (retention policy on the bucket).

**Before every deploy with a schema change**, take an extra backup, e.g. by
starting a one-off job from the backup CronJob
(`kubectl -n <namespace> create job --from=cronjob/<backup-cronjob> <job-name>`)
and waiting until it has completed.

## Restore drill

Test the backups regularly with an automated restore drill, e.g. a weekly
`CronJob` that

1. downloads the newest dump and verifies its checksum,
2. restores it into a throwaway MySQL 8 (or PostgreSQL) inside the job pod
   (no network access needed, the live database is never touched),
3. counts tables and rows (users, leagues, teams, events, results, players,
   pubs, `alembic_version`) and fails if the schema or core data is missing.

A failed drill should alert you the same way a failed backup does.

## Restoring production

1. Scale the app down so nothing writes:
   `kubectl -n <namespace> scale deploy/<leagueledger-deployment> --replicas=0`.
2. Download the dump and check it:
   `aws s3 cp s3://<your-bucket>/<prefix>/<ts>.sql .`
   and compare `sha256sum` with `<ts>.sql.sha256`.
3. Import into the MySQL pod:
   `kubectl -n <namespace> exec -i deploy/<mysql-deployment> -- sh -c 'mysql -uroot -p"$MYSQL_ROOT_PASSWORD" <database>' < <ts>.sql`.
4. Scale the app up again. On start, `python -m app.migrate` brings the schema
   to the current Alembic head if the dump is older.

With Docker Compose instead of Kubernetes, see the backup and restore commands
in [Docker Deployment](docker.md#database-backups).
