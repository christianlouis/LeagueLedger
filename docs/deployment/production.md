# Production Setup

This page describes what a production installation of LeagueLedger needs,
independent of where it runs. `docker-compose.yml` in the repository is a
**development** stack (MySQL on tmpfs, `--reload`, demo data, Mailpit) and is
not meant for production. For the container basics and the full list of
optional settings see [Docker Deployment](docker.md).

## Container image

The `Dockerfile` builds the production image:

* Python 3.13, application in `/app`, runs as the unprivileged user `app`
  (UID/GID 10001).
* The only path the app writes to is `/app/app/static/uploads` (profile
  pictures). Mount a volume there and make it writable for UID 10001.
* Start command: `python -m app.migrate` (Alembic migrations), then
  `uvicorn app.main:app` on port 8000 with `--proxy-headers`. No `--reload`.

CI (`.github/workflows/docker-build.yml`) publishes the image as
`ghcr.io/christianlouis/leagueledger`: `latest` and `sha-<commit>` from
`main`, `develop-<commit>` from `develop`, and semantic version tags from
`v*` Git tags. Deploy a fixed tag (`sha-…` or a version), not `latest`, so a
rollback is a one-line change.

## Required configuration

| Variable | Notes |
| --- | --- |
| `LEAGUELEDGER_ENV` | Leave unset or `production`. Anything except `development`/`test` counts as production. |
| `SECRET_KEY` | At least 32 random characters; the app refuses to start without it. Signs session cookies and the unsubscribe links, so **every replica and every cron job needs the same key**. Generate: `python -c "import secrets; print(secrets.token_urlsafe(48))"` |
| `LEAGUELEDGER_BASE_URL` | Public `https://` URL. Used in mails, calendar feeds and OAuth callbacks; its origin is trusted by the CSRF and CORS checks. |
| `DATABASE_URL` or `DB_*` | See [Database](#database) |
| `ADMIN_EMAIL` | First admin, created at the first start if no admin exists. Without `ADMIN_PASSWORD` a random password is printed once to the log. |
| `MAIL_SERVER`, `MAIL_PORT`, `MAIL_USERNAME`, `MAIL_PASSWORD`, `MAIL_FROM`, `MAIL_FROM_NAME`, `MAIL_STARTTLS`, `MAIL_SSL_TLS` | SMTP for verification, password reset, invitations and the night mail |

Everything else (OAuth providers, Stripe, wallets, Web Push, MCP, Sentry,
score sheet scanning, custom domains, pub groups) is optional and off until
its variables are set. See [Configuration](../getting-started/configuration.md)
and [Docker Deployment](docker.md#0-security-settings-required).

### Secrets

Keep `SECRET_KEY`, database credentials, SMTP password, OAuth client secrets,
webhook secrets (`LEAGUELEDGER_RESULTS_WEBHOOK_SECRET`,
`LEAGUELEDGER_ENTITLEMENTS_SECRET`, `STRIPE_WEBHOOK_SECRET`), wallet keys and
`ANTHROPIC_API_KEY` in your platform's secret store (a Kubernetes `Secret`,
Docker secrets, …), not in the image or in a committed `.env`. The image does
not contain `.env` files (`.dockerignore`). Rotating `SECRET_KEY` logs
everybody out and invalidates unsubscribe links in mails already sent.

## Database

Use **PostgreSQL 14 or newer** (recommended, required for several replicas
with high availability) or **MySQL 8**. SQLite is not suitable for
production. Set either

```bash
DATABASE_URL=postgresql://<user>:<password>@<host>:5432/<database>
```

or `DB_DRIVER=postgresql` with `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`,
`DB_PASS`. Connect to the primary directly or through a session-mode pooler;
a transaction-mode pooler breaks the migration lock. Details, the move from
MySQL and cluster recommendations: [PostgreSQL & Replicas](postgresql.md).

### Migrations on start

Every container runs `python -m app.migrate` before uvicorn:

* An empty database is created from the Alembic revisions; an existing one is
  upgraded to the latest revision.
* A database lock (`pg_advisory_lock` / MySQL `GET_LOCK`) serialises
  containers that start at the same time; the others wait up to 10 minutes.
* If the migration fails, the container exits non-zero and the old version
  keeps serving (with a rolling update).
* `MIGRATE_DB_WAIT_SECONDS` (default 120) is how long it waits for the
  database to become reachable.

Take a backup before deploying a release with a schema change; revisions are
additive, but there is no automatic downgrade. See
[Database Migrations](../development/database-migrations.md) and
[Backup & Recovery](backup-recovery.md).

## Reverse proxy and HTTPS

Run LeagueLedger behind a TLS-terminating reverse proxy or ingress:

* Forward `X-Forwarded-For` and `X-Forwarded-Proto`, and set
  `FORWARDED_ALLOW_IPS` to the proxy's address (or network), so uvicorn uses
  the real client IP (rate limits, audit) and knows the request came via
  HTTPS. The default `127.0.0.1` trusts nobody else.
* Pass the original `Host` header through. The CSRF check compares the
  browser's `Origin` with the request's host and `LEAGUELEDGER_BASE_URL`.
* With an `https://` base URL the session cookie gets the `Secure` flag
  automatically (`SESSION_COOKIE_SECURE` overrides it).
* Allow request bodies of a few MB (profile pictures up to
  `MAX_PROFILE_PICTURE_BYTES`, default 2 MB; score sheet photos).

## Health checks

| Path | Use as | Meaning |
| --- | --- | --- |
| `/livez` | liveness | The process answers. No database access. |
| `/healthz` | readiness / startup | Migrations and startup are done and the database answers; `503` otherwise. |

Give the startup probe enough time for the migration step (it may wait for
another pod's lock).

## Scheduled jobs

The web process runs its own small background loops (booking housekeeping,
outbound webhooks, wallet updates). Two tasks run as separate scheduled
commands from the same image, with the same environment as the web app:

| Command | Schedule | Purpose |
| --- | --- | --- |
| `python -m app.night_mail` | every 15 minutes | Mails (and Web Push) the morning after a quiz night, see [Night Mail](night-mail.md) |
| `python -m app.admin_audit prune` | daily | Deletes audit log entries older than 365 days (`--days N` to change) |

Both are idempotent; run each as a single instance (for example a Kubernetes
`CronJob` with `concurrencyPolicy: Forbid`).

## Example: Kubernetes

A minimal Deployment; Service, Ingress, Secret and the CronJobs are omitted.

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: leagueledger
spec:
  replicas: 2
  selector:
    matchLabels: {app: leagueledger}
  template:
    metadata:
      labels: {app: leagueledger}
    spec:
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        fsGroup: 10001
      containers:
        - name: app
          image: ghcr.io/christianlouis/leagueledger:sha-<commit>
          ports:
            - containerPort: 8000
          envFrom:
            - secretRef: {name: leagueledger-env}       # SECRET_KEY, DATABASE_URL, MAIL_*, ...
            - configMapRef: {name: leagueledger-config} # LEAGUELEDGER_BASE_URL, FORWARDED_ALLOW_IPS, ...
          startupProbe:
            httpGet: {path: /healthz, port: 8000}
            periodSeconds: 5
            failureThreshold: 150
          readinessProbe:
            httpGet: {path: /healthz, port: 8000}
          livenessProbe:
            httpGet: {path: /livez, port: 8000}
          volumeMounts:
            - name: uploads
              mountPath: /app/app/static/uploads
      volumes:
        - name: uploads
          persistentVolumeClaim:
            claimName: leagueledger-uploads   # ReadWriteMany for more than one replica
```

Before going to more than one replica, read [Scaling](scaling.md).

## Checklist

- [ ] `SECRET_KEY` set, the same for all replicas and jobs
- [ ] `LEAGUELEDGER_BASE_URL` is the public `https://` address
- [ ] PostgreSQL (or MySQL 8) with backups and a tested restore
- [ ] Proxy passes `Host`, `X-Forwarded-*`; `FORWARDED_ALLOW_IPS` set
- [ ] Volume for `/app/app/static/uploads`, writable for UID 10001
- [ ] SMTP configured and tested (verification mail arrives)
- [ ] `ADMIN_EMAIL` set; first admin password taken from the log and changed
- [ ] Night-mail job scheduled; audit-log prune scheduled
- [ ] Optional: `SENTRY_DSN` for error reports
