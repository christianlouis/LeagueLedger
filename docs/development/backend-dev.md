# Backend Development

LeagueLedger is a FastAPI application (Python 3.13 in the Docker image and in
CI) with SQLAlchemy models, Alembic migrations and Jinja2 templates.

## Running it locally

The quickest way is the compose stack (MySQL, Mailpit, phpMyAdmin, the app
with `--reload` and demo data):

```bash
docker compose up
```

The app is then on <http://localhost:8000>, Mailpit (which catches every
outgoing mail) on <http://localhost:8025>. The MySQL container keeps its data
in `tmpfs`, so the database starts empty after every `docker compose down`.

Without Docker, point the app at any supported database and run the two steps
the container runs:

```bash
pip install -r requirements.txt -r requirements-dev.txt
export LEAGUELEDGER_ENV=development
export DATABASE_URL=postgresql://user:pass@localhost:5432/leagueledger   # or DB_* variables
python -m app.migrate
uvicorn app.main:app --reload
```

`LEAGUELEDGER_ENV=development` lets the app start without a `SECRET_KEY`
(a random one per process is used). Add `LEAGUELEDGER_SEED_DEMO=true` for demo
users and teams. See [Installation](../getting-started/installation.md).

## Code layout

| Path | What |
| --- | --- |
| `app/main.py` | Creates the FastAPI app, adds middleware, starts background loops, includes all routers |
| `app/views/` | Routers: one module per area (`quizmaster.py`, `leagues.py`, `api_v1.py`, …); `teams/` is a package |
| `app/*.py` | Domain logic used by the views, e.g. `quiz_results.py` (results, scoring, quizmaster rights), `bookings.py`, `night_mail.py`, `outbound_webhooks.py`, `wallet.py`, `public_api.py` |
| `app/models.py` | All SQLAlchemy models ([Database Schema](database-schema.md)) |
| `app/db.py` | Engine, `SessionLocal`, `get_db` dependency, database URL from the environment |
| `app/migrate.py`, `migrations/` | Alembic migration step and revisions |
| `app/db_init.py` | Startup: schema check, first admin from `ADMIN_EMAIL`, optional demo seed |
| `app/auth/` | Session auth backend, OAuth providers, account linking, permission decorators |
| `app/utils/` | Mail, rate limiter, upload handling, auth helpers |
| `app/mcp_server/` | MCP server and its OAuth server |
| `app/i18n/`, `app/templates_config.py` | Translations and language selection; the shared `templates` instance |
| `app/security_config.py`, `app/security_headers.py`, `app/csrf.py` | Security settings, CSP, origin check |
| `app/tools/` | Operator tools (`mysql_to_postgres`) |

Keep the logic in the domain modules and the views thin: the views parse the
request, check permissions, call the domain module and render a template or
redirect. The domain modules are what the unit tests exercise most.

## Middleware

Added in `app/main.py`; the request passes them in this order:

1. `CustomDomainMiddleware`: pub showcases on their own domain (`CUSTOM_DOMAINS_ENABLED`)
2. `SecurityHeadersMiddleware`: CSP with per-request nonce and other headers
3. `McpDispatchMiddleware`: `/mcp`, `/oauth/…`, `/.well-known/…` (only with `MCP_ENABLED`)
4. `CORSMiddleware`: only `LEAGUELEDGER_BASE_URL` and `CORS_ALLOWED_ORIGINS`
5. `OriginCheckMiddleware`: CSRF protection (below)
6. `SessionMiddleware`: signed session cookie (`SECRET_KEY`, `SameSite=Lax`)
7. `AuthenticationMiddleware` with `SessionAuthBackend`: loads the user
8. a small middleware that applies `?lang=` and sets `request.state.user`

## Authentication

* The session cookie holds `user_id`. `SessionAuthBackend`
  (`app/auth/middleware.py`) loads the user on every request and sets scopes
  `authenticated`, `admin` (for `users.is_admin`) and `verified`. A deactivated
  or deleted account loses its session immediately.
* Password login, registration, verification and reset live in
  `app/views/auth.py`; passwords are hashed with bcrypt (passlib).
* OAuth/OIDC providers (Google, GitHub, Microsoft, LinkedIn, Apple, Authentik,
  netID, …) are classes in `app/auth/oauth.py` and `app/auth/apple.py`,
  enabled when their client id and secret are set. Linking a login to an
  existing account by e-mail is in `app/auth/linking.py`.
* API v1 and MCP use bearer tokens, not the session.

Permission checks:

* Admin pages: `@require_admin(...)` or the `get_admin_user` dependency from
  `app/auth/permissions.py`.
* Everything below admin is league-, venue- or pub-scoped. Use the existing
  helpers (`can_enter_results`, `can_edit_event`, `can_edit_showcase`,
  `can_invite`, …) instead of writing a new check. They are listed in
  [Roles and Permissions](../administration/roles-and-permissions.md).

## CSRF

Two layers protect state-changing requests:

1. **Origin check** (`app/csrf.py`, for every app): a POST/PUT/PATCH/DELETE
   that carries the session cookie must have an `Origin` (or `Referer`) equal
   to the request's own host or a trusted origin; otherwise `403`. Requests
   without the cookie (webhooks, API calls) pass. Endpoints that must accept
   cross-site posts are listed in `exempt_paths` in `app/main.py`.
2. **Form tokens** in most management forms: `csrf_token(request)` puts a
   token into the session and the template, `csrf_valid(request, submitted)`
   checks it (`app/views/quizmaster.py`). Use the same pair in new forms.

## Settings

Configuration is read from environment variables (a `.env` file is loaded
with python-dotenv; `.env.template` lists the common ones). Security-relevant
values are centralised and validated in `app/security_config.py`:
`LEAGUELEDGER_ENV` (anything other than `development`/`test` counts as
production), `SECRET_KEY` (required in production, at least 32 characters),
`LEAGUELEDGER_BASE_URL`, `CORS_ALLOWED_ORIGINS`, `SESSION_COOKIE_SECURE`.
Optional features are switched on by their variables (for example
`MCP_ENABLED`, `PUB_GROUPS_ENABLED`, `SENTRY_DSN`, `STRIPE_SECRET_KEY`,
`VAPID_PUBLIC_KEY`). For the full list see [Configuration](../getting-started/configuration.md)
and [Docker Deployment](../deployment/docker.md).

## Adding a route

1. Put the handler into the matching module in `app/views/` (or a new module
   with its own `router = APIRouter()`).
2. Get the database with `db: Session = Depends(get_db)` and the user from the
   session (`request.user` / `request.state.user`, or the module's
   `current_user` helper). Redirect anonymous visitors to
   `/auth/login?next=…`.
3. Check permissions with an existing helper; refuse with a redirect or `403`.
4. For forms: include the CSRF token and check it on POST. Answer a successful
   POST with a `303` redirect.
5. Render with the shared `templates` instance from `app/templates_config.py`
   and wrap every user-facing string in `_()` (see
   [Frontend Development](frontend-dev.md)).
6. Administrative changes go into the audit log:
   `admin_audit.audit(db, user, action, target, changes)`.
7. Register a new router in `app/main.py` with `app.include_router(...)` and a
   prefix. Mind the order: more specific prefixes before catch-alls.
8. Write tests (see [Testing](testing.md)); `tests/unit/views/conftest.py`
   shows how to mount routers on a small test app with SQLite.

## Adding a database change

Change `app/models.py`, then create and review an Alembic revision. Revisions
are numbered: pass the next number as the revision id and rename the
generated file to match (`alembic.ini` would otherwise prefix it with the
date):

```bash
alembic revision --autogenerate --rev-id 0022_team_foo -m "add foo to teams"
mv migrations/versions/*_0022_team_foo_*.py migrations/versions/0022_team_foo.py
python -m app.migrate
alembic check
```

Revisions must be additive and work on MySQL, PostgreSQL and SQLite. The
full checklist is in [Database Migrations](database-migrations.md).

## Background work

The web process runs three loops, started in the startup hook of
`app/main.py`: booking housekeeping (every 5 minutes), outbound webhook
delivery (every 30 seconds) and wallet pass refresh (every 10 minutes). They
are written so that several replicas can run them at the same time. Jobs that
must run once on a schedule (the night mail, pruning the audit log) are
separate commands for a cron job, see
[Architecture](architecture.md#background-work) and
[Night Mail](../deployment/night-mail.md).

A new loop belongs in the startup hook only if it is safe to run in every
process at once (claim rows with a conditional `UPDATE`, as
`outbound_webhooks.claim` does). Anything that must run exactly once per
schedule should be a `python -m app.<module>` command instead.

## Linting

```bash
ruff check .
```

Ruff runs in CI with the rules from `pyproject.toml` (`E`, `F`, `I`, `B`).
