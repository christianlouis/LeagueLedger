# Backup & Recovery

## Daily backup

Production (namespace `leagueledger-prod`) is backed up by the shared CronJob
`velero/mysql-logical-backup` in `christianlouis/k8s-cluster-state`
(`infrastructure/native-backups/mysql-mongodb-logical-backups.yaml`):

- every day at 05:30 Europe/Berlin, `mysqldump --single-transaction` of the
  `leagueledger` database, run inside the MySQL pod;
- uploaded with a SHA-256 checksum to the Hetzner object storage bucket
  `k8s-smithers-backup` under `database-dumps/mysql/leagueledger-prod/mysql/<timestamp>.sql`.

**Before every deploy with a schema change**, take an extra backup: in Argo CD
(app `native-backups`), run the action *create-job* on the CronJob
`velero/mysql-logical-backup` and wait until the job is Healthy.

## Restore drill

The CronJob `velero/leagueledger-restore-drill`
(`infrastructure/native-backups/leagueledger-restore-drill.yaml`) runs every
Sunday at 07:30 and can be started at any time with the Argo action
*create-job*. It

1. downloads the newest dump and verifies its checksum,
2. restores it into a throwaway MySQL 8 inside the job pod (no network, the live
   database is never touched),
3. counts tables and rows (users, leagues, teams, events, results, players,
   pubs, `alembic_version`) and fails if the schema or core data is missing.

First drill: 2026-12-05, dump `2026-12-05T17-24-01Z.sql`, checksum OK,
29 tables, Alembic revision recorded, restore time under a second.

## Restoring production

1. Scale the app down so nothing writes:
   `kubectl -n leagueledger-prod scale deploy/leagueledger --replicas=0`.
2. Download the dump and check it:
   `aws s3 cp s3://k8s-smithers-backup/database-dumps/mysql/leagueledger-prod/mysql/<ts>.sql .`
   and compare `sha256sum` with `<ts>.sql.sha256`.
3. Import into the MySQL pod:
   `kubectl -n leagueledger-prod exec -i deploy/mysql -- sh -c 'mysql -uroot -p"$MYSQL_ROOT_PASSWORD" leagueledger' < <ts>.sql`.
4. Scale the app up again. On start, `python -m app.migrate` brings the schema
   to the current Alembic head if the dump is older.
