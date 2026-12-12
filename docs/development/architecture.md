# System Architecture

This page explains how LeagueLedger is put together: which parts exist, how a
request travels through them, how permissions work, what runs in the
background and what the app talks to. It is the starting point for new
developers; the other pages in this section go deeper.

## Overview

LeagueLedger is a single FastAPI application (Python 3.13). Pages are
rendered on the server with Jinja2 and styled with a prebuilt Tailwind
stylesheet; a few small vanilla JavaScript files add interactivity. Data lives
in PostgreSQL or MySQL 8 and is accessed through SQLAlchemy 2; the schema is
managed with Alembic.

There is no separate frontend build at runtime, no cache server and no
message queue. The database is the only shared state between processes and
replicas: outboxes, delivery logs and locks are all tables or database locks.

## Component diagram

```mermaid
graph TD
    Browser["Browser / PWA"] --> MW
    ApiClient["API client, website, WordPress plugin"] --> MW
    McpClient["MCP client, e.g. Claude"] --> MW
    Senders["Quizarium, shop, Stripe, Apple Wallet"] --> MW

    subgraph App["FastAPI process (app/main.py)"]
        MW["Middleware stack"] --> Views["Routers in app/views/"]
        MW --> MCP["MCP server + OAuth, app/mcp_server/"]
        Views --> Domain["Domain modules app/*.py"]
        MCP --> Domain
        Views --> Templates["Jinja2 templates + static files"]
        Loops["Background loops: bookings, webhooks, wallet"] --> Domain
        Domain --> ORM["SQLAlchemy models, app/models.py"]
    end

    ORM --> DB[("PostgreSQL / MySQL 8")]
    Migrate["python -m app.migrate, Alembic"] --> DB
    Cron["Cron: python -m app.night_mail"] --> Domain

    Domain --> SMTP["SMTP server"]
    Domain --> Stripe["Stripe API"]
    Domain --> Wallets["Apple APNs / Google Wallet API"]
    Domain --> Push["Web Push services"]
    Domain --> Claude["Anthropic API, score sheet scan"]
    Domain --> Quizarium["Quizarium, night answers"]
    Domain --> Hooks["Pub webhook receivers"]
    Views --> IdP["OAuth / OIDC providers"]
```

## Code organisation

There is no separate service layer. Routers are thin; the logic lives in
plain modules next to `app/main.py`.

| Path | What |
| --- | --- |
| `app/main.py` | Creates the app, adds the middleware, starts the background loops, includes every router |
| `app/views/` | Routers (HTTP endpoints), one module per area; `teams/` is a package |
| `app/*.py` | Domain modules, e.g. `quiz_results.py` (results, scoring, quizmaster rights), `seasons.py`, `league_tables.py`, `bookings.py`, `night_mail.py`, `outbound_webhooks.py`, `wallet.py`, `push.py`, `public_api.py`, `api_keys.py`, `invitations.py`, `admin_audit.py` |
| `app/models.py` | All SQLAlchemy models on one declarative `Base` |
| `app/db.py` | Engine, `SessionLocal`, the `get_db` dependency, database URL from the environment |
| `app/migrate.py`, `migrations/` | The migration step and the Alembic revisions |
| `app/db_migrations.py` | **Frozen** pre-Alembic migrations, only for the one-time catch-up of very old databases |
| `app/db_init.py` | Startup: schema check, first admin from `ADMIN_EMAIL`, optional demo data |
| `app/auth/` | Session authentication backend, OAuth/OIDC providers, account linking, admin checks |
| `app/mcp_server/` | MCP server (Streamable HTTP on `/mcp`) and its own OAuth authorization server |
| `app/security_config.py`, `app/security_headers.py`, `app/csrf.py`, `app/custom_domains.py` | Security settings, CSP, CSRF origin check, pub domains |
| `app/i18n/` | Translation catalogs and language selection |
| `app/templates_config.py` | The shared `templates` instance and its template globals |
| `app/utils/` | Mail, in-process rate limiter, uploads, small auth helpers |
| `app/tools/` | Operator tools (`mysql_to_postgres`) |

Some domain modules are also command-line entry points, see
[Background work](#background-work).

## Request lifecycle

The middleware is added in `app/main.py`. The last one added runs first, so a
request passes them in this order:

| # | Middleware | Purpose |
| --- | --- | --- |
| 1 | `CustomDomainMiddleware` (`app/custom_domains.py`) | On a pub's own domain (`CUSTOM_DOMAINS_ENABLED`): `/` shows the showcase, public pages are served, everything else redirects to the main address |
| 2 | `SecurityHeadersMiddleware` (`app/security_headers.py`) | Per-request CSP nonce, `Content-Security-Policy`, `X-Frame-Options`, `X-Content-Type-Options`, `Referrer-Policy` |
| 3 | `McpDispatchMiddleware` (`app/mcp_server/app.py`) | Only with `MCP_ENABLED`: hands `/mcp`, `/oauth/…` and the OAuth `/.well-known/…` paths to the MCP app; they never see the session |
| 4 | `CORSMiddleware` | Only `LEAGUELEDGER_BASE_URL` and `CORS_ALLOWED_ORIGINS` |
| 5 | `OriginCheckMiddleware` (`app/csrf.py`) | CSRF: cookie-carrying POST/PUT/PATCH/DELETE must come from the app's own origin |
| 6 | `SessionMiddleware` | Signed session cookie (`SECRET_KEY`, `SameSite=Lax`, `Secure` per `SESSION_COOKIE_SECURE`) |
| 7 | `AuthenticationMiddleware` + `SessionAuthBackend` | Loads the user from `session["user_id"]` and sets the scopes |
| 8 | `add_template_globals` | Applies `?lang=` and sets `request.state.user` |

Then:

1. **Routing**: FastAPI matches the path to a router. Order matters where
   prefixes overlap (see [API Reference](api-reference.md#page-routes)).
2. **Handler**: the view gets a database session with `Depends(get_db)`,
   reads the user from the session, checks permissions with a helper from a
   domain module, validates the form or JSON body and calls the domain module.
3. **Database**: SQLAlchemy sessions, one per request; the handler commits.
4. **Response**: HTML through the shared `templates` instance, JSON for the
   APIs, or a `303` redirect after a successful form post.
5. **On the way out**: the security headers are added to every response.

Errors: a custom handler renders `error.html` for 404s, API v1 answers its own
`{"error": "<code>"}` JSON, and unhandled exceptions are reported to Sentry
when `SENTRY_DSN` is set (`app/monitoring.py`).

## Authentication and permissions

### Who is calling

| Caller | Credential | Where it is checked |
| --- | --- | --- |
| Browser | Signed session cookie holding `user_id` | `SessionAuthBackend` in `app/auth/middleware.py` |
| API v1 client | Optional key `Authorization: Bearer ll_…` (SHA-256 hash stored) | `app/views/api_v1.py`, `app/api_keys.py` |
| MCP client | OAuth access token issued by LeagueLedger itself | `app/mcp_server/` |
| Webhook sender | HMAC signature with a shared secret (results, entitlements), Stripe signature, PassKit `ApplePass` token | The receiving view |

Browser login is by password (bcrypt via passlib, rate limited per account
and per IP) or through an OAuth/OIDC provider (`app/auth/oauth.py`,
`app/auth/apple.py`: Google, Apple, GitHub, Facebook, Microsoft, LinkedIn,
Discord, Authentik, netID). A provider's button appears only when its client
id and secret are set. `app/auth/linking.py` decides when a provider login may
be attached to an existing account.

`SessionAuthBackend` gives every logged-in user the scope `authenticated`,
plus `admin` for `users.is_admin`, `verified` for `users.is_verified`, and
`oauth:<provider>` after a provider login. A deactivated or deleted account
has its session cleared on the next request, on every device.

### Roles

| Role | Stored in | Scope |
| --- | --- | --- |
| Admin | `users.is_admin` | Everything |
| Pub publican | `pub_publicans` | All leagues of a pub (`leagues.pub_id`) |
| Venue publican | `venue_publicans` | One venue (by name) in one league |
| Quizmaster | `league_quizmasters` | One league, one venue or all venues; extra rights `can_edit_all_nights`, `can_merge_teams` |
| Team captain / team admin | `team_membership.is_captain`, `is_admin` | One team |
| Player | `team_membership` | Own teams and profile |

### Where the checks are

* `app/auth/permissions.py` holds only the admin checks: the
  `@require_admin(redirect_url=...)` decorator (anonymous visitors are
  redirected or get `401`, logged-in non-admins get `403`) and the
  `get_admin_user` dependency.
* Everything below admin is decided by helpers in the domain modules, which
  read the role tables above. The central ones are in `app/quiz_results.py`:
  `quizmaster_scopes`, `can_enter_results`, `can_edit_event`,
  `can_merge_teams`, `is_publican`. Others sit next to their feature:
  `can_edit_showcase` (`showcase.py`), `can_setup_pub`, `can_create_league`
  (`pub_setup.py`), `can_invite` (`invitations.py`), `can_manage_keys`
  (`api_keys.py`), `can_print_winner_cards` (`winner_cards.py`),
  `can_export_league` (`csv_export.py`), `can_download_certificates`
  (`certificates.py`), `can_manage_venue` (`views/quizmaster.py`).
* An API key acts with the rights its creator has in the key's league at the
  moment of the call; losing the role makes the key useless.
* `tests/unit/views/test_rbac_matrix.py` checks route by route that no role
  reaches another league's data.

The user-facing description of the roles is in
[Roles and Permissions](../administration/roles-and-permissions.md).

## Data model overview

A **league** is the central unit: teams, seasons, quiz nights (`events`), QR
codes, quizmaster grants and API keys belong to one league. A **pub** can run
leagues (`leagues.pub_id`); inside a league a venue is identified by its name
(`events.location`).

```mermaid
erDiagram
    PUBS ||--o{ LEAGUES : runs
    LEAGUES ||--o{ SEASONS : has
    LEAGUES ||--o{ TEAMS : has
    LEAGUES ||--o{ EVENTS : "quiz nights"
    LEAGUES ||--o{ QR_CODES : has
    USERS }o--o{ TEAMS : "team_membership"
    EVENTS ||--o{ EVENT_RESULTS : "one per team"
    EVENTS ||--o{ EVENT_PLAYERS : "who played"
    QR_CODES ||--o{ QR_REDEMPTIONS : "redeemed"
    PUBS ||--o{ PUB_TABLES : "seat plan"
    EVENTS ||--o{ TABLE_BOOKINGS : "bookings"
    PUBS ||--o{ PUB_WEBHOOKS : "receivers"
    PUB_WEBHOOKS ||--o{ WEBHOOK_DELIVERIES : outbox
```

League tables are not stored: they are computed on every request from
`event_results` (placement points per the league's rules) and
`qr_redemptions`. The full list of tables is in
[Database Schema](database-schema.md).

## Background work

The web process starts three loops in its startup hook (`app/main.py`). They
run in every process and every replica and are written so that this is safe
(conditional updates, leases, compare-and-set):

| Loop | Interval | What it does |
| --- | --- | --- |
| Booking housekeeping | 5 minutes | Asks Stripe about open payments, mails paid bookings, frees expired holds, deletes guest contact data some weeks after the night (`bookings.run_housekeeping`) |
| Outbound webhooks | 30 seconds | Sends due rows of `webhook_deliveries` with retries; prunes old deliveries once an hour (`outbound_webhooks.run_once`) |
| Wallet refresh | 10 minutes | Recomputes wallet passes, pushes changed ones to Apple devices and patches Google objects; does nothing if no wallet is configured (`wallet.run_refresh`) |

Jobs that must run once on a schedule are commands for a cron job (for
example a Kubernetes CronJob):

| Command | What |
| --- | --- |
| `python -m app.night_mail [--dry-run]` | Mail after the quiz night, then the "results are out" Web Push. See [Night Mail](../deployment/night-mail.md) |
| `python -m app.admin_audit prune [--days N]` | Delete audit entries older than the retention period (365 days) |
| `python -m app.outbound_webhooks [--prune]` | One delivery round by hand (the loop normally does this) |

Other commands: `python -m app.migrate` (schema, before the app starts),
`python -m app.push --generate-keys` (VAPID key pair),
`python -m app.tools.mysql_to_postgres` (copy a MySQL database into
PostgreSQL, see [PostgreSQL & Replicas](../deployment/postgresql.md)).

## Integrations

| Integration | Direction | Code | Switched on by | Docs |
| --- | --- | --- | --- | --- |
| Quiz results webhook | In (HMAC) | `views/quiz_results.py`, `quiz_results.py` | `LEAGUELEDGER_RESULTS_WEBHOOK_SECRET` | [Quiz Results Webhook](../integrations/quiz-results-webhook.md) |
| Pub subscription (shop) | In (HMAC) | `views/entitlements.py`, `entitlements.py` | `LEAGUELEDGER_ENTITLEMENTS_SECRET` (falls back to the results secret) | [Entitlements](../integrations/entitlements.md) |
| Night answers from Quizarium | Out (signed GET) | `night_answers.py` | `NIGHT_ANSWERS_URL`, `NIGHT_ANSWERS_SECRET` | [Night Answers](../integrations/night-answers.md) |
| Outbound webhooks per pub | Out (HMAC, outbox) | `outbound_webhooks.py`, `views/pub_webhooks.py` | Configured per pub in the UI | [Outbound Webhooks](../integrations/outbound-webhooks.md) |
| Public API v1 | In (optional key) | `views/api_v1.py`, `public_api.py`, `api_keys.py` | Always on | [Public API v1](../integrations/public-api.md) |
| Older public JSON, embed, WordPress plugin | In (anonymous) | `views/public.py`, `views/pub_pages.py`, `integrations/wordpress/` | Always on | [Embed & WordPress](../integrations/embed-and-wordpress.md) |
| MCP server | In (OAuth) | `mcp_server/`, `views/mcp_consent.py` | `MCP_ENABLED` | [MCP Server](../integrations/mcp.md) |
| Table booking payments | Out to Stripe, webhook in | `bookings.py`, `views/bookings.py` | `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET` | [Table Booking](../integrations/table-booking.md) |
| Wallet passes | Out (APNs, Google Wallet API), PassKit web service in | `wallet.py`, `wallet_apple.py`, `wallet_google.py`, `views/wallet.py` | `APPLE_WALLET_*`, `GOOGLE_WALLET_*` | [Wallet Passes](../integrations/wallet-passes.md) |
| Web Push | Out | `push.py`, `views/push.py` | `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY` | [Configuration](../getting-started/configuration.md) |
| Score sheet scan | Out to the Anthropic API | `score_sheet_scan.py` | `ANTHROPIC_API_KEY` | [Quizmaster Results](../user-guide/quizmaster.md) |
| Mail | Out (SMTP) | `utils/mail.py` | `MAIL_*` | [Email Service](../integrations/email-service.md) |
| Social login | Out (OAuth/OIDC) | `auth/` | `<PROVIDER>_CLIENT_ID` / `_SECRET` | [Social Login](../integrations/social-login.md) |
| Pub domains | In (via a proxy worker) | `custom_domains.py`, `integrations/cloudflare/` | `CUSTOM_DOMAINS_ENABLED` | [Pub Showcase](../integrations/pub-showcase.md) |
| Error monitoring | Out | `monitoring.py` | `SENTRY_DSN` | [Configuration](../getting-started/configuration.md) |

Outbound HTTP calls to addresses that pubs enter (webhook receivers) only go
to public IP addresses; the resolver checks this before every delivery.

## Configuration

All configuration comes from environment variables; a `.env` file is loaded
with python-dotenv, and `.env.template` lists the common ones. Security
settings are read and validated in one place, `app/security_config.py`:

* `LEAGUELEDGER_ENV`: `development` or `test` relax the checks; anything
  else, including unset, counts as production.
* `SECRET_KEY`: required in production (at least 32 characters). It signs the
  session cookie and derives the MCP client secrets.
* `LEAGUELEDGER_BASE_URL`, `CORS_ALLOWED_ORIGINS`, `SESSION_COOKIE_SECURE`.

The database comes from `DATABASE_URL` or `DB_DRIVER` + `DB_HOST`, `DB_PORT`,
`DB_NAME`, `DB_USER`, `DB_PASS` (`app/db.py`). Optional features are off until
their variables are set (see the integrations table). The full list is in
[Configuration](../getting-started/configuration.md).

## Deployment shape

* **One Docker image** (`Dockerfile`, Python 3.13, unprivileged user). Its
  command runs `python -m app.migrate` and then `uvicorn app.main:app` with
  `--proxy-headers`; `WEB_CONCURRENCY` sets the number of worker processes
  and `FORWARDED_ALLOW_IPS` the trusted proxy.
* **Several replicas** can run side by side. Migrations are serialised by a
  database lock, the background loops are replica-safe, and the session is a
  signed cookie. Two things are per process: the rate limiters
  (`app/utils/rate_limit.py`) and uploaded profile pictures on disk
  (`app/static/uploads/`), which need a shared volume. See
  [Scaling](../deployment/scaling.md).
* **Health probes**: `/livez` (process answers) and `/healthz` (startup
  finished and the database answers).
* **Cron job** for the night mail and the audit-log pruning.
* **Database**: PostgreSQL is the production target; MySQL 8 is still
  supported. See [PostgreSQL & Replicas](../deployment/postgresql.md).
* **CI/CD**: GitHub Actions run the tests and build the image; pushes to
  `main` publish it. Deploying to production is a separate, manual workflow.
  See [Docker Deployment](../deployment/docker.md) and
  [Production Setup](../deployment/production.md).

## Directory structure

```
LeagueLedger/
├── app/
│   ├── main.py             # FastAPI app, middleware, background loops, routers
│   ├── db.py               # Engine, session factory, get_db
│   ├── models.py           # SQLAlchemy models
│   ├── migrate.py          # python -m app.migrate
│   ├── db_migrations.py    # Frozen pre-Alembic migrations
│   ├── db_init.py          # Startup checks, first admin, demo data
│   ├── *.py                # Domain modules
│   ├── auth/               # Session auth backend, OAuth providers, admin checks
│   ├── i18n/               # Language selection, locales/{de,en}/LC_MESSAGES/messages.po
│   ├── mcp_server/         # MCP server and its OAuth endpoints
│   ├── share_fonts/        # Fonts for the generated share images
│   ├── static/             # CSS, JS, vendored libraries, fonts, images, uploads
│   ├── templates/          # Jinja2 templates
│   ├── tools/              # Operator tools (mysql_to_postgres)
│   ├── utils/              # Mail, rate limiter, uploads, auth helpers
│   └── views/              # Routers
├── migrations/             # Alembic environment and revisions (versions/)
├── tests/                  # pytest suite (tests/unit, PostgreSQL plugin)
├── scripts/                # CSS build, migration CI helper, other helpers
├── integrations/           # Cloudflare worker for pub domains, WordPress plugin
├── docker/                 # phpMyAdmin image for the local stack
├── docs/                   # This documentation (MkDocs)
├── alembic.ini
├── Dockerfile              # Production image
└── docker-compose.yml      # Local development stack
```

## Next steps

- [Backend Development](backend-dev.md): run the app, add a route, add a
  database change
- [Frontend Development](frontend-dev.md): templates, CSP, Tailwind,
  translations, PWA
- [API Reference](api-reference.md): every HTTP endpoint by purpose
- [Database Schema](database-schema.md) and
  [Database Migrations](database-migrations.md)
- [Testing](testing.md): fixtures, CI jobs
