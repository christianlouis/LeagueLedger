# Docker Deployment

The repository contains two Docker setups that are easy to mix up:

* the `Dockerfile`, which builds the **production image**, and
* `docker-compose.yml`, which is a **local development stack** (MySQL 8 on
  `tmpfs`, `--reload`, demo data, phpMyAdmin, Mailpit). Do not run it on a
  server.

This page covers both. For everything around the container (database,
reverse proxy, secrets, scheduled jobs, Kubernetes) read
[Production Setup](production.md); every environment variable is listed in
[Configuration](../getting-started/configuration.md).

## The production image

### Published images

CI (`.github/workflows/docker-build.yml`) builds the image for `linux/amd64`
and pushes it to two registries with the same tags:

* `ghcr.io/christianlouis/leagueledger`
* `christianlouis/leagueledger` (Docker Hub)

| Tag | Built from |
| --- | --- |
| `latest` | every push to `main` |
| `sha-<full commit sha>` | every push to `main` or `develop` |
| `develop-<full commit sha>` | every push to `develop` |
| `1.2.3`, `1.2`, `1` | Git tags `v1.2.3` |

Deploy a fixed tag (`sha-…` or a version), not `latest`, so an update and a
rollback are one-line changes. To build the image yourself:
`docker build -t leagueledger .`

### What is in it

| | |
| --- | --- |
| Base | `python:3.13` (Debian), application in `/app` |
| User | `app`, UID/GID `10001`, no shell. The code is owned by root and read-only for the app. |
| Port | `8000` (HTTP, no TLS) |
| Writable path | `/app/app/static/uploads` only (profile pictures). Mount a volume there, writable for UID 10001. |
| Health check | none built in; use `GET /livez` (liveness) and `GET /healthz` (readiness), see [Production Setup](production.md#health-checks) |
| Not included | `.env` files, `tests/`, `docs/`, `.git` (`.dockerignore`) |

The container command is:

```sh
python -m app.migrate && exec uvicorn app.main:app --host 0.0.0.0 --port 8000 \
  --proxy-headers --forwarded-allow-ips "${FORWARDED_ALLOW_IPS:-127.0.0.1}" \
  --workers ${WEB_CONCURRENCY:-1}
```

1. `python -m app.migrate` brings the database schema to the latest Alembic
   revision (an empty database is created from scratch). It waits up to
   `MIGRATE_DB_WAIT_SECONDS` (default 120) for the database and exits non-zero
   on failure, so the app never starts on a half-migrated schema. See
   [Database Migrations](../development/database-migrations.md).
2. uvicorn serves the app without `--reload`. `FORWARDED_ALLOW_IPS` must list
   your reverse proxy, otherwise rate limits and the audit log see the proxy's
   IP instead of the client's. `WEB_CONCURRENCY` sets the worker count, see
   [Scaling](scaling.md#workers-per-container).

The same image runs the scheduled jobs; override the command, for example
`python -m app.night_mail` (see [Production Setup](production.md#scheduled-jobs)).

### Run it with `docker run`

```bash
docker run -d --name leagueledger \
  -p 8000:8000 \
  -e LEAGUELEDGER_BASE_URL=https://quiz.example.org \
  -e SECRET_KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')" \
  -e DATABASE_URL=postgresql://leagueledger:secret@db.example.org:5432/leagueledger \
  -e ADMIN_EMAIL=admin@example.org \
  -e MAIL_SERVER=smtp.example.org -e MAIL_USERNAME=... -e MAIL_PASSWORD=... \
  -e MAIL_FROM=noreply@example.org \
  -e FORWARDED_ALLOW_IPS=172.17.0.1 \
  -e TZ=Europe/Berlin \
  -v leagueledger_uploads:/app/app/static/uploads \
  ghcr.io/christianlouis/leagueledger:sha-<commit>

curl -s http://localhost:8000/healthz     # {"status": "ok"} once migrated
docker logs leagueledger 2>&1 | grep 'generated password'  # only if ADMIN_PASSWORD was not set
```

Generate `SECRET_KEY` once and keep it: a new key logs everybody out and
breaks the unsubscribe links of mails already sent. In practice, keep all
values in an env file (`--env-file leagueledger.env`, not committed).

### Example: production `compose.yaml` with PostgreSQL

A small single-server setup. Put TLS in front of it (see
[Production Setup](production.md#reverse-proxy-and-https)) and keep the env
file out of version control.

```yaml
services:
  db:
    image: postgres:16
    restart: unless-stopped
    environment:
      POSTGRES_DB: leagueledger
      POSTGRES_USER: leagueledger
      POSTGRES_PASSWORD: ${DB_PASSWORD:?set DB_PASSWORD}
    volumes:
      - db_data:/var/lib/postgresql/data
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U leagueledger -d leagueledger"]
      interval: 5s
      retries: 20

  app:
    image: ghcr.io/christianlouis/leagueledger:sha-<commit>
    restart: unless-stopped
    depends_on:
      db: {condition: service_healthy}
    env_file: leagueledger.env    # SECRET_KEY, LEAGUELEDGER_BASE_URL, ADMIN_EMAIL, MAIL_*, ...
    environment:
      DATABASE_URL: postgresql://leagueledger:${DB_PASSWORD}@db:5432/leagueledger
      FORWARDED_ALLOW_IPS: "*"    # only if port 8000 is reachable by your proxy alone
      TZ: Europe/Berlin
    ports:
      - "127.0.0.1:8000:8000"     # the reverse proxy on the host connects here
    volumes:
      - uploads:/app/app/static/uploads
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3)"]
      interval: 30s
      timeout: 5s
      start_period: 120s

  jobs:
    # Night mail + "results are out" push every 15 minutes (single instance).
    image: ghcr.io/christianlouis/leagueledger:sha-<commit>
    restart: unless-stopped
    depends_on:
      app: {condition: service_healthy}
    env_file: leagueledger.env
    environment:
      DATABASE_URL: postgresql://leagueledger:${DB_PASSWORD}@db:5432/leagueledger
      TZ: Europe/Berlin
    command: ["sh", "-c", "while true; do python -m app.night_mail; sleep 900; done"]

volumes:
  db_data:
  uploads:
```

Run the audit-log prune once a day from the host's cron, e.g.
`docker compose exec -T app python -m app.admin_audit prune`. Back up the
database with `pg_dump` (see [Backup & Recovery](backup-recovery.md)).

`FORWARDED_ALLOW_IPS: "*"` trusts `X-Forwarded-*` from any client that can
reach port 8000. That is only safe because the port is bound to `127.0.0.1`
and the proxy on the host is the only client; otherwise list the proxy's IP.

### Updating

Pull or set the new tag and recreate the containers. The new container
migrates the schema before it starts serving:

```bash
docker compose pull && docker compose up -d
docker compose logs -f app   # "Database is at revision ..." then uvicorn's startup lines
```

Take a database backup first when the release contains a migration; there is
no automatic downgrade.

## The development stack (`docker-compose.yml`)

```bash
git clone https://github.com/christianlouis/LeagueLedger.git
cd LeagueLedger
cp .env.template .env      # optional: ADMIN_EMAIL, ADMIN_PASSWORD, OAuth credentials
docker compose up --build
```

| Service | Address | Notes |
| --- | --- | --- |
| `app` | `http://localhost:8000` | Built from the `Dockerfile`, but runs `python -m app.migrate && exec uvicorn app.main:app --host 0.0.0.0 --reload` with the repository mounted at `/app`, so code changes apply at once. `LEAGUELEDGER_ENV=development`, `LEAGUELEDGER_SEED_DEMO=true`. |
| `db` | `localhost:3306` | MySQL 8, database `pubquiz_db`, user `pubquiz_user` / `pubquiz_pass`, root password `root_pass`. Stored on `tmpfs`: **all data is lost when the container stops.** |
| `phpmyadmin` | `http://localhost:8001` | Database browser, logged in as `pubquiz_user`. |
| `mailpit` | `http://localhost:8025` (UI), `localhost:1025` (SMTP) | Catches every mail the app sends. |

The `app` service sets the database and Mailpit settings itself and passes
`SECRET_KEY`, `ADMIN_EMAIL`, `ADMIN_PASSWORD`, `LEAGUELEDGER_BASE_URL` and most
OAuth credentials through from `.env`. Because the repository is mounted, the
app also loads `.env` itself at start-up (values in `docker-compose.yml` win).
The `MAIL_USE_CREDENTIALS` and `MAIL_VALIDATE_CERTS` entries in the compose
file are ignored by the app.

Useful commands:

```bash
docker compose logs -f app                       # follow the app log
docker compose exec app python -m app.night_mail --dry-run
docker compose exec db mysql -upubquiz_user -ppubquiz_pass pubquiz_db

# Dump and restore the (ephemeral) development database
docker compose exec db mysqldump -uroot -proot_pass pubquiz_db > backup.sql
docker compose exec -T db mysql -uroot -proot_pass pubquiz_db < backup.sql

docker compose down                              # stop; the database is gone afterwards
```

## Troubleshooting

| Symptom | Check |
| --- | --- |
| Container exits right after start | `docker logs <container>`. `SECRET_KEY is not set ... Refusing to start in production`: set a key of at least 32 characters. A migration error: fix the cause (often database credentials or permissions) and restart; the app never starts on a failed migration. |
| `/healthz` stays `503 starting` | Migrations or the startup steps are still running, or another container holds the migration lock (it waits up to 10 minutes). |
| `/healthz` answers `503 database_unavailable` | The database stopped answering after startup. |
| Logs show `postgresql on localhost` / `mysql on localhost` | No database configured: `DATABASE_URL` or `DB_*` did not reach the container. The startup log names backend, host and database (never the password). |
| Links in mails or QR codes point to the wrong host | Set `LEAGUELEDGER_BASE_URL`. |
| Forms answer `403 CSRF check failed: cross-site request blocked.`, or OAuth fails with `redirect_uri` errors | The proxy does not pass `Host` / `X-Forwarded-Proto`, or `LEAGUELEDGER_BASE_URL` differs from the address in the browser. See [Production Setup](production.md#reverse-proxy-and-https). |
| Profile picture upload fails | The uploads volume is not writable for UID 10001. |
| No mails | Look for `SMTP error:` in the log and check the `MAIL_*` values: STARTTLS on 587 or `MAIL_SSL_TLS=True` on 465, never both. See [Email Service](../integrations/email-service.md). |
