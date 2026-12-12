# Docker Deployment

This guide covers running LeagueLedger with Docker. The repository contains two
things that are easy to mix up:

* the `Dockerfile`, which builds the **production image** (Python 3.13, runs as
  UID 10001, `python -m app.migrate` then uvicorn without `--reload`), and
* `docker-compose.yml`, which is a **local development stack** (MySQL 8 on
  `tmpfs`, `--reload`, demo data, phpMyAdmin, Mailpit).

For a production installation read [Production Setup](production.md) as well.

## Prerequisites

Before deploying LeagueLedger with Docker, ensure you have:

- **Docker**: Version 20.10.0 or higher
- **Docker Compose**: Version 2.0.0 or higher
- **Git**: For cloning the repository (optional)
- **Basic Docker knowledge**: Understanding of containers and Docker Compose

## Quick Deployment

For a quick deployment using default settings:

```bash
# Clone the repository
git clone https://github.com/christianlouis/LeagueLedger.git
cd LeagueLedger

# Create and configure the environment file
cp .env.template .env
# Edit the .env file with your preferred text editor

# Start the development stack
docker compose up -d
```

The app container runs `python -m app.migrate` (Alembic schema migrations) and
then `uvicorn app.main:app --host 0.0.0.0 --reload`. The stack sets the database
and mail settings itself and takes `SECRET_KEY`, `ADMIN_EMAIL`,
`ADMIN_PASSWORD` and the OAuth credentials from `.env`.

## Docker Compose Configuration

LeagueLedger's Docker setup includes multiple services defined in `docker-compose.yml`:

### Services Overview

- **app**: The main LeagueLedger application
- **db**: MySQL 8 database. It uses `tmpfs`, so all data is lost when the container stops
- **phpmyadmin**: Web interface for database management
- **mailpit**: Email testing service that captures all outgoing emails

### Important Configuration Parameters

#### Application Service

```yaml
app:
  build: .
  container_name: pubquiz_app
  restart: unless-stopped
  depends_on:
    db:
      condition: service_healthy
  environment:
    # Database configuration
    DB_HOST: "db"
    DB_PORT: "3306"
    DB_NAME: "pubquiz_db"
    DB_USER: "pubquiz_user"
    DB_PASS: "pubquiz_pass"
    LEAGUELEDGER_ENV: "development"
    LEAGUELEDGER_SEED_DEMO: "true"
    # ... mail (Mailpit) and OAuth variables
  command: sh -c "python -m app.migrate && exec uvicorn app.main:app --host 0.0.0.0 --reload"
  ports:
    - "8000:8000"
  volumes:
    - ./:/app:delegated
```

#### Database Service

```yaml
db:
  image: mysql:8.0
  container_name: pubquiz_mysql
  restart: always
  environment:
    MYSQL_DATABASE: "pubquiz_db"
    MYSQL_USER: "pubquiz_user"
    MYSQL_PASSWORD: "pubquiz_pass"
    MYSQL_ROOT_PASSWORD: "root_pass"
  ports:
    - "3306:3306"
  tmpfs:
    - /var/lib/mysql  # ephemeral, data is lost on restart
```

## Environment Configuration

For the production image, pass the configuration as environment variables
(start from `.env.template`). The most important options:

```
# Database: PostgreSQL (recommended) or MySQL 8. A complete URL ...
DATABASE_URL=postgresql://<user>:<password>@<db-host>:5432/<database>
# ... or DB_DRIVER (mysql default, or postgresql), DB_HOST, DB_PORT, DB_NAME, DB_USER, DB_PASS

# Security (see "Security settings" below)
LEAGUELEDGER_ENV=production
SECRET_KEY=<at least 32 random characters>
LEAGUELEDGER_BASE_URL=https://your-domain.example
ADMIN_EMAIL=admin@your-domain.example

# Inbound quiz results webhook (POST /api/v1/results); unset = disabled
LEAGUELEDGER_RESULTS_WEBHOOK_SECRET=long-random-string

# Email Configuration
MAIL_USERNAME=your-email@example.com
MAIL_PASSWORD=your-email-password
MAIL_FROM=noreply@example.com
MAIL_PORT=587
MAIL_SERVER=smtp.example.com
MAIL_STARTTLS=True
MAIL_SSL_TLS=False
MAIL_FROM_NAME=LeagueLedger

# OAuth Configuration
# ... provider-specific settings

# Error monitoring (optional, see "Error monitoring (Sentry)" below)
SENTRY_DSN=
```

## Production Deployment Considerations

For production deployments, make the following adjustments:

### 0. Security settings (required)

| Variable | Purpose |
|---|---|
| `LEAGUELEDGER_ENV` | `production` (default). The app refuses to start without a strong `SECRET_KEY`. `development` only for local work. |
| `SECRET_KEY` | Session signing key, min. 32 characters. Generate with `python -c "import secrets; print(secrets.token_urlsafe(48))"`. |
| `LEAGUELEDGER_BASE_URL` | Public URL. Its origin is trusted for CORS and the CSRF origin check. |
| `CORS_ALLOWED_ORIGINS` | Optional extra trusted origins, comma-separated. `*` is ignored. |
| `SESSION_COOKIE_SECURE` | Secure flag for the session cookie. Defaults to true for `https://` base URLs. |
| `ADMIN_EMAIL` / `ADMIN_PASSWORD` / `ADMIN_USERNAME` | First admin, created on start-up if no admin exists. Without `ADMIN_PASSWORD` a random password is logged once. |
| `LEAGUELEDGER_SEED_DEMO` | Demo data with known passwords. Ignored in production. |
| `ADMIN_OAUTH_PROVIDER` | Optional provider id (e.g. `authentik`). Lets the `ADMIN_EMAIL` admin sign in through that provider: on start-up the admin account is reserved for it, and the first login binds the provider's subject (the e-mail must count as verified). Accounts already bound to a provider are left alone. |
| `PUB_GROUPS_ENABLED` | `true` switches on pub groups (networks of pubs with a joint group table under `/leaderboard/groups/<slug>`, managed at `/admin/pub-groups`). Off by default. |
| `OAUTH_TRUSTED_EMAIL_PROVIDERS` | Comma-separated provider ids (e.g. `authentik`) whose e-mail addresses count as verified even without an `email_verified` claim. Only list IdPs you control. See "OAuth account linking" below. |
| `FORWARDED_ALLOW_IPS` | IP(s) of your reverse proxy. The image runs uvicorn with `--proxy-headers`, so the real client IP is used for rate limits only when the proxy is listed here. Default `127.0.0.1`. |
| `WEB_CONCURRENCY` | Uvicorn worker count, default `1`. Rate limits are counted per process, so each extra worker (or replica) raises the effective limit; see [Scaling](scaling.md). |
| `ANTHROPIC_API_KEY` / `SCORE_SHEET_MODEL` / `SCORE_SHEET_EFFORT` | Optional. Enables reading photographed score sheets into the result form via the Claude API (model default `claude-sonnet-5-5`, effort default `low`). The photo is sent to Anthropic and not stored. Unset key = feature hidden. See the quizmaster guide. |
| `VAPID_PUBLIC_KEY` / `VAPID_PRIVATE_KEY` / `VAPID_SUBJECT` | Optional. Enables Web Push (#279): players switch it on per device in the profile and get "results are out" after a night they played (sent by the night-mail CronJob, 08:00-23:00 Europe/Berlin) and, as captain, join requests. Create a pair with `python -m app.push --generate-keys`. `VAPID_SUBJECT` defaults to `mailto:` + `ADMIN_EMAIL`. Unset keys = feature hidden. `PUSH_MAX_AGE_DAYS` (default 2) limits how old a night may be. |
| `NIGHT_ANSWERS_ENABLED` / `NIGHT_ANSWERS_URL` / `NIGHT_ANSWERS_SECRET` | Optional, off by default. Shows checked-in players the questions and answers of a Quizarium night for 14 days; LeagueLedger fetches them from Quizarium per request and never stores them. `NIGHT_ANSWERS_URL` is the Quizarium endpoint base (e.g. `http://<quizarium-host>:3000/api/leagueledger/v1/night-answers`); without `NIGHT_ANSWERS_SECRET` the first entry of `LEAGUELEDGER_RESULTS_WEBHOOK_SECRET` signs the request. See [Night answers](../integrations/night-answers.md). |
| `MAX_PROFILE_PICTURE_BYTES` | Upload limit for profile pictures, default 2 MB. Uploads are decoded and re-encoded (JPEG/PNG/WebP only, max. 512x512). |

The production image runs as the unprivileged user `app` (UID 10001) without `--reload`.
Before uvicorn starts, the container runs `python -m app.migrate` (Alembic schema migrations,
see [Database migrations](../development/database-migrations.md)). If it fails, the container
exits non-zero and the app does not start. `MIGRATE_DB_WAIT_SECONDS` (default 120) sets how long
it waits for the database to become reachable.
If you mount a volume for `/app/app/static/uploads`, make it writable for UID 10001.
`docker-compose.yml` is the local development stack and keeps `--reload` on purpose.

#### OAuth account linking

A social/OIDC login is attached to an existing account with the same e-mail address
only if the provider confirms the address (`email_verified`, or the provider is listed
in `OAUTH_TRUSTED_EMAIL_PROVIDERS`). Microsoft and Facebook never count as verified.
Admin accounts are never linked to a new provider automatically; they keep using the
login method they already have, unless the operator sets `ADMIN_OAUTH_PROVIDER` for the
`ADMIN_EMAIL` account. To use Google/Apple for an admin, sign in once with the
existing method and connect the provider under *Profile > Connected logins*.
If your Authentik does not send `email_verified: true`,
either fix the scope mapping in Authentik or set `OAUTH_TRUSTED_EMAIL_PROVIDERS=authentik`
(only if Authentik itself verifies e-mail addresses).

#### Rate limits

Login: 5 attempts per account and 60 per client IP within 5 minutes; password reset
mails: 5 per IP per 15 minutes; QR code lookups/redemptions as before.

#### QR code redemptions

Every redemption is stored in `qr_redemptions` (who, when, which team, code, points,
client IP); the leaderboard sums this table. A code can be redeemed once per team and
once per user; multi-use codes stop at `max_uses`. Admins see the records under
Admin -> "QR Redemptions (audit)". Redemptions made before this table existed are
copied into it on start-up.

State-changing requests (POST/PUT/PATCH/DELETE) that carry the session cookie must come
from the app's own host or a trusted origin (`Origin`/`Referer` check). A reverse proxy
must therefore pass the original `Host` (or `X-Forwarded-Host`) header through.

### 1. Secure Database Configuration

Do not run production on the `docker-compose.yml` development stack. Use a
PostgreSQL (recommended) or MySQL 8 server with persistent storage, see
[Production Setup](production.md#database) and [PostgreSQL & Replicas](postgresql.md).
If you build your own compose file around MySQL, at least replace the example
credentials:

```yaml
db:
  environment:
    MYSQL_DATABASE: "your_production_db"
    MYSQL_USER: "your_production_user"
    MYSQL_PASSWORD: "your_strong_password"
    MYSQL_ROOT_PASSWORD: "your_very_strong_root_password"
```

### 2. Persistent Storage

Remove the `tmpfs` entry and add volumes for the database and for the upload
folder (profile pictures, writable for UID 10001):

```yaml
services:
  db:
    volumes:
      - leagueledger_db_data:/var/lib/mysql
  app:
    volumes:
      - leagueledger_uploads:/app/app/static/uploads

volumes:
  leagueledger_db_data:
  leagueledger_uploads:
```

### 3. Email Configuration

For production, replace Mailpit with a real SMTP server in your `.env` file:

```
MAIL_USERNAME=your-production-email@yourdomain.com
MAIL_PASSWORD=your-email-password
MAIL_FROM=noreply@yourdomain.com
MAIL_PORT=587
MAIL_SERVER=smtp.yourdomain.com
MAIL_STARTTLS=True
MAIL_SSL_TLS=False
MAIL_FROM_NAME=LeagueLedger
```

### 4. HTTPS Setup

For secure access, you should add an HTTPS proxy such as Traefik or Nginx:

```yaml
services:
  app:
    # ... existing configuration
    labels:
      - "traefik.enable=true"
      - "traefik.http.routers.leagueledger.rule=Host(`leagueledger.yourdomain.com`)"
      - "traefik.http.routers.leagueledger.entrypoints=websecure"
      - "traefik.http.routers.leagueledger.tls.certresolver=myresolver"

  traefik:
    image: traefik:v2.9
    ports:
      - "80:80"
      - "443:443"
    volumes:
      - "/var/run/docker.sock:/var/run/docker.sock:ro"
      - "./traefik/config:/etc/traefik"
      - "./traefik/letsencrypt:/letsencrypt"
    # ... additional Traefik configuration
```

### 5. OAuth Callback URLs

Update the OAuth provider configuration in your `.env` file to use your production domain:

```
# OAuth Callback URLs
LEAGUELEDGER_BASE_URL=https://leagueledger.yourdomain.com
```

### 6. Error Monitoring (Sentry)

LeagueLedger can report unhandled exceptions to [Sentry](https://sentry.io)
(or a self-hosted Sentry/GlitchTip). It is **off by default**: without
`SENTRY_DSN` the SDK is not initialised and nothing is sent.

| Variable | Default | Meaning |
|---|---|---|
| `SENTRY_DSN` | empty (disabled) | Project DSN from Sentry. Setting it enables error reporting. |
| `SENTRY_ENVIRONMENT` | value of `LEAGUELEDGER_ENV` (`production`) | Environment tag shown in Sentry, e.g. `production` or `staging`. |
| `SENTRY_TRACES_SAMPLE_RATE` | `0` | Share of requests sent as performance traces (`0.0`-`1.0`). `0` = errors only. |

Privacy: `send_default_pii` is off; request bodies and stack-frame local
variables are never attached. A
`before_send` hook (`app/monitoring.py`) additionally removes cookies, form/JSON
bodies, query strings and credential headers (`Authorization`, `Cookie`,
API keys) and strips user data down to the internal user id. Sentry's own
`SENTRY_RELEASE` variable can be set to tag events with a version.

On startup the log shows `Sentry error monitoring enabled (environment=...)`
when it is active.

## Container Management

### Starting Services

```bash
# Start all services in the background
docker compose up -d

# Start a specific service
docker compose up -d app
```

### Stopping Services

```bash
# Stop all services
docker compose down

# Stop services without removing containers
docker compose stop
```

### Viewing Logs

```bash
# View logs for all services
docker compose logs

# Follow logs for a specific service
docker compose logs -f app

# See the last 100 lines of logs
docker compose logs --tail=100 app
```

### Restarting Services

```bash
# Restart all services
docker compose restart

# Restart a specific service
docker compose restart app
```

## Database Management

### Accessing the Database

In the development stack you can access the database using phpMyAdmin at
`http://localhost:8001`.

Or connect directly to MySQL:
```bash
docker compose exec db mysql -upubquiz_user -ppubquiz_pass pubquiz_db
```

### Database Backups

Create a backup:
```bash
docker compose exec db mysqldump -uroot -proot_pass pubquiz_db > backup_$(date +%Y-%m-%d_%H-%M-%S).sql
```

Restore a backup:
```bash
cat backup_file.sql | docker compose exec -T db mysql -uroot -proot_pass pubquiz_db
```

## Troubleshooting

### Common Issues

#### Container Fails to Start

Check the logs:
```bash
docker compose logs app
```

#### Database Connection Issues

Verify the database is running and healthy:
```bash
docker compose ps db
```

Ensure environment variables are correct:
```bash
docker compose exec app env | grep DB_
```

#### Email Not Working

Check Mailpit interface at `http://localhost:8025` to see if emails are being captured.

If using a real SMTP server, check the `MAIL_*` variables inside the container
and look for SMTP errors in the application log:
```bash
docker compose exec app env | grep MAIL_
docker compose logs app | grep -i smtp
```

`MAIL_STARTTLS=True` with port 587 and `MAIL_SSL_TLS=True` with port 465 are the
usual combinations; do not enable both.

## Updating LeagueLedger

To update to a newer version:

```bash
# Pull the latest changes
git pull

# Rebuild and restart containers (migrations run automatically on start)
docker compose up -d --build
```

## Scaling for Production

LeagueLedger scales horizontally: run several identical app containers behind
a load balancer on one shared database. No cache server or message queue is
needed. The replicas must share the database, the `SECRET_KEY`, the
configuration and the upload folder; the night mail and the audit-log prune run
as single scheduled jobs, not in every replica. Details are in
[Scaling](scaling.md).

## Next Steps

- [Production Setup](production.md): Additional production environment considerations
- [Scaling](scaling.md): Detailed guidance on scaling LeagueLedger
- [Backup & Recovery](backup-recovery.md): Comprehensive backup strategies