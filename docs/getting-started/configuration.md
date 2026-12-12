# Configuration

LeagueLedger is configured entirely through environment variables. On start-up
the app also reads a `.env` file in the working directory (python-dotenv), so
for a local install you can copy `.env.template` to `.env` and fill it in.
In Docker and Kubernetes, pass the variables to the container instead.

Every optional feature is **off** while its variables are empty: the matching
buttons and pages are simply hidden.

!!! tip "Minimum for a production server"
    `SECRET_KEY`, `LEAGUELEDGER_BASE_URL`, `ADMIN_EMAIL`, the database
    (`DATABASE_URL` or `DB_*`) and the `MAIL_*` settings. Everything else has a
    working default or is optional.

## Application and security

| Variable | Default | Purpose |
|---|---|---|
| `LEAGUELEDGER_ENV` | `production` | `development`, `dev`, `test`, `testing` or `local` relax the start-up checks. Any other value (or none) counts as production. |
| `SECRET_KEY` | – | Signs sessions, check-in links and other tokens. **Required in production**: at least 32 characters and not one of the placeholders that were ever published in this repository, otherwise the app refuses to start. In development a random key is generated per process (sessions do not survive a restart). Generate one with `python -c "import secrets; print(secrets.token_urlsafe(48))"`. |
| `LEAGUELEDGER_BASE_URL` | see note | Public address of the instance, e.g. `https://app.example.org`. Its origin is trusted for CORS and the CSRF origin check, and it is used for links in e-mails, OAuth callback URLs, QR codes and the calendar feed. |
| `APP_BASE_URL` | – | Older name, only read as a fallback for e-mail links and the calendar feed when `LEAGUELEDGER_BASE_URL` is empty. |
| `CORS_ALLOWED_ORIGINS` | – | Extra trusted origins, comma-separated (e.g. a site that embeds LeagueLedger). `*` is ignored on purpose. |
| `SESSION_COOKIE_SECURE` | `true` for `https://` base URLs | Secure flag of the session cookie. |
| `TZ_LOCAL` | `Europe/Berlin` | Local time zone of the quiz nights. Times are stored as naive local times; this zone is used for booking deadlines, the validity of winner cards and the night mail. The pub showcase and the calendar feed always use Europe/Berlin. |

!!! warning "Always set `LEAGUELEDGER_BASE_URL`"
    Without it, the parts of the app fall back to different values: the
    security checks and QR codes use `https://rover.leagueledger.net`, e-mails
    use `http://localhost:8000`, and OAuth callbacks and the calendar feed use
    the address of the incoming request. Behind a TLS-terminating proxy the
    request address is `http://`, which identity providers reject.

## Web server

These are read by the container command in the `Dockerfile`, not by the app.

| Variable | Default | Purpose |
|---|---|---|
| `FORWARDED_ALLOW_IPS` | `127.0.0.1` | IP(s) of your reverse proxy. Uvicorn runs with `--proxy-headers`; only listed proxies are trusted, so rate limits see the real client IP. |
| `WEB_CONCURRENCY` | `1` | Uvicorn workers. Rate limits live in process memory, so keep it at 1 unless you scale with more replicas behind a load balancer and accept per-process limits. |
| `MIGRATE_DB_WAIT_SECONDS` | `120` | How long `python -m app.migrate` waits for the database before giving up. |

## First admin and demo data

| Variable | Default | Purpose |
|---|---|---|
| `ADMIN_EMAIL` | – | On start-up, when no admin exists, this account is created (or an existing user with this e-mail is promoted). Also the only account that may use `/setup`. |
| `ADMIN_PASSWORD` | random | Password for a newly created admin, at least 12 characters. Without it a random password is written to the log **once**. |
| `ADMIN_USERNAME` | local part of `ADMIN_EMAIL` | Username of a newly created admin. |
| `ADMIN_OAUTH_PROVIDER` | – | Provider id (e.g. `authentik`) through which the `ADMIN_EMAIL` account may sign in. See [Social Login](../integrations/social-login.md). |
| `LEAGUELEDGER_SEED_DEMO` | `false` | Seeds demo users and teams with well-known passwords. Ignored (with an error in the log) when the environment is production. |

## Database

MySQL/MariaDB (PyMySQL) and PostgreSQL (psycopg 3) are supported. See
[PostgreSQL & Replicas](../deployment/postgresql.md) for details.

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | – | Complete URL; wins over all `DB_*` values. `postgres://` / `postgresql://` are mapped to psycopg 3, `mysql://` to PyMySQL. |
| `DB_DRIVER` | `mysql` | `mysql` (also `mariadb`) or `postgresql` (also `postgres`, `pg`). |
| `DB_HOST` | `localhost` | |
| `DB_PORT` | `3306` / `5432` | Depends on `DB_DRIVER`. |
| `DB_NAME` | `pubquiz_db` | |
| `DB_USER` | `pubquiz_user` | Percent-decoded, so `p%40ss` means `p@ss`. |
| `DB_PASS` | `pubquiz_pass` | Percent-decoded like `DB_USER`. |

The defaults match the development database in `docker-compose.yml`; set real
values everywhere else.

## E-mail

SMTP settings are read once at start-up. See [Email Service](../integrations/email-service.md).

| Variable | Default | Purpose |
|---|---|---|
| `MAIL_SERVER` | `smtp.example.com` | SMTP host. |
| `MAIL_PORT` | `587` | |
| `MAIL_STARTTLS` | `True` | Upgrade the connection with STARTTLS (ignored when `MAIL_SSL_TLS` is on). |
| `MAIL_SSL_TLS` | `False` | Connect with implicit TLS (usually port 465). |
| `MAIL_USERNAME` / `MAIL_PASSWORD` | – | SMTP login; skipped when either is empty. |
| `MAIL_FROM` | `noreply@leagueledger.com` | Sender address. |
| `MAIL_FROM_NAME` | `LeagueLedger` | Sender name. |
| `NIGHT_MAIL_SEND_HOUR` | `9` | Local hour on the day after a quiz night when the night mail goes out. |
| `NIGHT_MAIL_MAX_AGE_DAYS` | `7` | Older nights are never mailed. |

The boolean `MAIL_*` values are only true when they read `true` (any case).

## Login providers

| Variable | Purpose |
|---|---|
| `GOOGLE_*`, `APPLE_*`, `FACEBOOK_*`, `GITHUB_*`, `LINKEDIN_*`, `MICROSOFT_*`, `DISCORD_*`, `AUTHENTIK_*`, `NETID_*` | Credentials per provider; a provider's button appears only when they are set. See [Social Login](../integrations/social-login.md) for the full list. |
| `OAUTH_TRUSTED_EMAIL_PROVIDERS` | Comma-separated provider ids whose e-mail addresses count as verified for account linking. Only list identity providers you control. |

## Integrations

| Variable | Purpose | Details |
|---|---|---|
| `LEAGUELEDGER_RESULTS_WEBHOOK_SECRET` | Enables the signed results webhook. Several comma-separated secrets allow key rotation. | [Quiz Results Webhook](../integrations/quiz-results-webhook.md) |
| `LEAGUELEDGER_ENTITLEMENTS_SECRET` | Secret(s) for subscription webhooks; falls back to the results webhook secret. | [Entitlements](../integrations/entitlements.md) |
| `NIGHT_ANSWERS_ENABLED`, `NIGHT_ANSWERS_URL`, `NIGHT_ANSWERS_SECRET` | Questions and answers from Quizarium for checked-in players. | [Night Answers](../integrations/night-answers.md) |
| `MCP_ENABLED` | `true` turns on the MCP server (`/mcp`). | [MCP Server](../integrations/mcp.md) |
| `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET` | Paid table bookings (tickets). | [Table booking](../integrations/table-booking.md) |
| `APPLE_WALLET_*`, `GOOGLE_WALLET_*` | Team passes for Apple and Google Wallet. PEM values can also be given as a file path in `<NAME>_FILE`. | [Wallet Passes](../integrations/wallet-passes.md) |
| `CUSTOM_DOMAINS_ENABLED`, `CUSTOM_DOMAIN_PROXY_SECRET`, `CUSTOM_DOMAIN_CNAME_TARGET` | Pubs on their own domain (CNAME target default `pubs.leagueledger.net`). | [Pub Showcase](../integrations/pub-showcase.md) |

## Optional features

| Variable | Default | Purpose |
|---|---|---|
| `ANTHROPIC_API_KEY` | – | Lets quizmasters photograph the score sheet instead of typing it ([Quizmaster Results](../user-guide/quizmaster.md)). |
| `SCORE_SHEET_MODEL` | `claude-sonnet-5-5` | Model for reading score sheets. |
| `SCORE_SHEET_EFFORT` | `low` | `low`, `medium`, `high`, `xhigh` or `max`. |
| `VAPID_PUBLIC_KEY` / `VAPID_PRIVATE_KEY` | – | Web Push notifications. Create a pair with `python -m app.push --generate-keys`. |
| `VAPID_SUBJECT` | `mailto:` + `ADMIN_EMAIL` | Contact sent to push services. |
| `PUSH_MAX_AGE_DAYS` | `2` | Nights older than this get no "results are out" push. |
| `PUB_GROUPS_ENABLED` | off | Pub groups with a joint group table (`/leaderboard/groups/<slug>`). |
| `MAX_PROFILE_PICTURE_BYTES` | `2097152` (2 MB) | Upload limit for profile pictures. |

Boolean feature switches (`MCP_ENABLED`, `PUB_GROUPS_ENABLED`,
`CUSTOM_DOMAINS_ENABLED`, `NIGHT_ANSWERS_ENABLED`, `LEAGUELEDGER_SEED_DEMO`)
accept `1`, `true`, `yes` or `on`.

## Error monitoring

| Variable | Default | Purpose |
|---|---|---|
| `SENTRY_DSN` | – | Enables Sentry. No cookies, request bodies, query strings, auth headers or local variables are sent. |
| `SENTRY_ENVIRONMENT` | value of `LEAGUELEDGER_ENV` | Environment tag in Sentry. |
| `SENTRY_TRACES_SAMPLE_RATE` | `0` | Share of requests sent as performance traces (0.0–1.0). |

## Settings that are not environment variables

League scoring (points per place, tie rule, rounds on the score sheet, ranks,
guest list) and seasons are set per league in the admin area, see
[League Management](../administration/league-management.md) and
[Points & Achievements](../user-guide/points-and-achievements.md).
