# System Architecture

This document gives an overview of the LeagueLedger code base to help developers find their way around.

## Overview

LeagueLedger is a single FastAPI application (Python 3.13). Pages are rendered on the server with Jinja2 templates and styled with Tailwind CSS; a small amount of JavaScript adds interactivity. Data lives in PostgreSQL (recommended) or MySQL 8 and is accessed through SQLAlchemy. The schema is managed with Alembic. There is no separate frontend build, cache server or message queue: the database is the only shared state.

## Architecture Diagram

```mermaid
graph TD
    Client[Browser / API client] --> MW[Middleware stack]
    MW --> Routers[Routers in app/views]
    MW --> MCP[MCP server, app/mcp_server]
    Routers --> Templates[Jinja2 templates]
    Routers --> Static[Static files]
    Routers --> Domain[Feature modules in app/*.py]
    Routers --> Auth[app/auth]
    Auth --> OAuth[OAuth / OIDC providers]
    Auth --> Local[Local login]
    Domain --> Email[SMTP mail, app/utils/mail.py]
    Domain --> QR[QR code generation]

    subgraph "Data Layer"
    Domain --> SQLAlchemy[SQLAlchemy ORM, app/models.py]
    MCP --> SQLAlchemy
    SQLAlchemy --> DB[(PostgreSQL / MySQL 8)]
    Alembic[Alembic, migrations/] --> DB
    end
```

## Core Components

### Backend Framework

LeagueLedger uses [FastAPI](https://fastapi.tiangolo.com/). `app/main.py` creates the application, adds the middleware and includes the routers from `app/views/`.

Key FastAPI/Starlette features used:

- **Dependency injection**: database sessions (`get_db` in `app/db.py`) and the current user / permission checks (`app/utils/auth.py`)
- **Pydantic models**: request and response schemas for the JSON APIs (`app/schemas.py`)
- **Middleware**: in request order, custom domains, security headers (CSP), the MCP dispatcher (only with `MCP_ENABLED`), CORS, the CSRF origin check, the signed session cookie, authentication and the template globals
- **Startup tasks**: the database check, the first admin, and background loops for booking housekeeping, outbound webhooks and wallet pass updates

### Code organisation

There is no separate service layer. The code is split like this:

- **`app/views/`**: the routers (HTTP endpoints). Larger areas have their own package, e.g. `app/views/teams/`.
- **`app/*.py` feature modules**: the business logic of each feature, e.g. `bookings.py`, `night_mail.py`, `quiz_results.py`, `league_tables.py`, `wallet.py`, `outbound_webhooks.py`. Routers call these modules; some modules are also command-line entry points (`python -m app.night_mail`, `python -m app.admin_audit prune`).
- **`app/auth/`**: login, OAuth/OIDC providers (`oauth.py`, `apple.py`, `provider_base.py`), account linking (`linking.py`), the session authentication backend (`middleware.py`) and permissions (`permissions.py`).
- **`app/mcp_server/`**: the MCP server (Streamable HTTP on `/mcp`) with its own OAuth authorization server. Off unless `MCP_ENABLED` is set. See [MCP](../integrations/mcp.md).
- **`app/tools/`**: operator tools, currently `mysql_to_postgres.py` for copying a MySQL database into PostgreSQL.
- **`app/utils/`**: shared helpers (auth dependencies, mail, rate limiting, uploads).

### Database

SQLAlchemy is the ORM:

- **Models**: `app/models.py`
- **Engine and sessions**: `app/db.py`, configured with `DATABASE_URL` or `DB_DRIVER`/`DB_HOST`/`DB_PORT`/`DB_NAME`/`DB_USER`/`DB_PASS` (PyMySQL for MySQL, psycopg 3 for PostgreSQL)
- **Migrations**: Alembic, revisions in `migrations/versions/`. `python -m app.migrate` applies them before the app starts (the Docker image does this on every start, serialised by a database lock). `app/db_migrations.py` is the **frozen** legacy migration code: it only runs once to bring a database from before Alembic up to the baseline and must not get new changes. See [Database Migrations](database-migrations.md).
- **Tests** run against in-memory SQLite; SQLite is not supported for running the app.

The data model centres around these entities (see [Database Schema](database-schema.md) for the full list):

- **User**, **OAuthAccount**: accounts and linked login providers
- **League**, **Season**, **Pub**: where and when quizzes are played
- **Team**, **TeamMembership**, **TeamJoinRequest**: teams and their players
- **Event**, **EventResult**, **EventPlayer**: quiz nights and their results
- **QRSet**, **QRCode**, **QRRedemption**: point codes and who redeemed them
- **TeamAchievement**: achievements earned by teams

### Authentication System

- **Session-based authentication**: a signed session cookie (Starlette `SessionMiddleware`) and `SessionAuthBackend` in `app/auth/middleware.py`
- **OAuth/OIDC**: social and single sign-on providers (Google, Apple, GitHub, Facebook, Microsoft, LinkedIn, Discord, Authentik, NetID); a provider's button only appears when its credentials are set
- **API keys** for the public API v1 and **OAuth bearer tokens** for MCP

### Frontend

- **Jinja2 templates** in `app/templates/` (base layout, template inheritance, template globals for the current user and language)
- **Tailwind CSS**, built with `scripts/build-css.sh` from `tailwind.config.js`
- **JavaScript and other static assets** in `app/static/`

### QR Code System

- **Generation**: QR codes and printable PDFs created with the `qrcode` library (`app/views/qr.py`)
- **Redemption**: players scan a code with their phone camera and open `/redeem/<code>`
- **Points**: every redemption is stored in `qr_redemptions`; the leaderboard sums that table

### Internationalization

- **Babel / gettext** for translations
- **Translation files** in `app/i18n/locales/` (German and English), compiled with `scripts/compile_translations.py`
- **Language selection** per user

## Data Flow

### Request Lifecycle

1. **Client request**: the browser sends an HTTP request
2. **Middleware**: custom domain, security headers, CORS, CSRF origin check, session, authentication, template globals
3. **Routing**: FastAPI matches the URL to a router in `app/views/`
4. **Handler**: the view function validates input and calls the feature modules
5. **Database access**: through the SQLAlchemy models
6. **Rendering**: HTML with Jinja2, or JSON for the APIs
7. **Response**: HTML, JSON or a redirect

### Authentication Flow

1. **Login request**: the user submits credentials
2. **Verification**: the password is checked against the stored hash (with rate limits per account and per IP)
3. **Session creation**: the user id is stored in the signed session cookie
4. **OAuth flow** (for social login):
   - Redirect to the provider
   - Provider authentication
   - Callback with authorization code
   - Token exchange
   - User info retrieval
   - Account creation, or linking to an existing account if the e-mail is verified

## Directory Structure

```
LeagueLedger/
├── app/                    # Application code
│   ├── main.py             # FastAPI app, middleware, routers, startup
│   ├── db.py               # Engine and session factory
│   ├── models.py           # SQLAlchemy models
│   ├── migrate.py          # python -m app.migrate (Alembic upgrade)
│   ├── db_migrations.py    # Frozen legacy migrations (pre-Alembic databases only)
│   ├── *.py                # Feature modules (bookings, night_mail, wallet, ...)
│   ├── auth/               # Login, OAuth providers, session auth backend, permissions
│   ├── i18n/               # Translations (locales/de, locales/en)
│   ├── mcp_server/         # MCP server and its OAuth endpoints
│   ├── static/             # CSS, JS, images, fonts, uploads
│   ├── templates/          # Jinja2 templates
│   ├── tools/              # Operator tools (mysql_to_postgres)
│   ├── utils/              # Shared helpers (auth, mail, rate limits, uploads)
│   └── views/              # Routers (HTTP endpoints)
├── migrations/             # Alembic environment and revisions (versions/)
├── docs/                   # Documentation (MkDocs)
├── docker/                 # Extra images (phpMyAdmin for the dev stack)
├── integrations/           # Cloudflare and WordPress integrations
├── scripts/                # Helper scripts (CSS build, translations, migration CI)
├── tests/                  # Test suite
├── alembic.ini
├── Dockerfile              # Production image
└── docker-compose.yml      # Local development stack
```

## Development Patterns

### Dependency Injection

FastAPI's dependency injection is used to:

- Provide database sessions
- Require a logged-in user or an admin
- Validate permissions

Example:

```python
@router.get("/secure-endpoint")
async def secure_endpoint(request: Request,
                          db: Session = Depends(get_db),
                          user: User = Depends(requires_login)):
    ...
```

### Error Handling

- **Exception handlers**: for HTTP errors
- **Error template**: `app/templates/error.html` for user-facing error pages
- **Logging** and optional Sentry reporting (`app/monitoring.py`, enabled with `SENTRY_DSN`)

## Next Steps

For more detailed information about the development aspects, refer to:

- [API Reference](api-reference.md)
- [Database Schema](database-schema.md)
- [Database Migrations](database-migrations.md)
- [Frontend Development](frontend-dev.md)
- [Backend Development](backend-dev.md)
- [Testing](testing.md)
