# Installation Guide

This guide will walk you through the process of installing LeagueLedger on your system.

## Prerequisites

Before installing LeagueLedger, make sure you have the following prerequisites:

- Python 3.13 (the version the Docker image and CI use)
- A database server: PostgreSQL (recommended) or MySQL 8 / MariaDB. SQLite is only used by the test suite and is not supported for running the app.
- pip (Python package manager)
- Git (optional, for cloning the repository)
- Docker and Docker Compose (optional, for containerized deployment)

## Option 1: Installation with Docker (Recommended)

The easiest way to get LeagueLedger up and running is using Docker and Docker Compose.

### Step 1: Clone the Repository

```bash
git clone https://github.com/christianlouis/LeagueLedger.git
cd LeagueLedger
```

### Step 2: Create Environment File

Copy the template to `.env` in the project root:

```bash
cp .env.template .env
```

Edit `.env` to configure your environment variables (see the
[Configuration Guide](configuration.md)). The development stack in
`docker-compose.yml` sets the database and Mailpit settings itself and passes
only a few values through from `.env`: `SECRET_KEY`, `ADMIN_EMAIL`,
`ADMIN_PASSWORD`, `LEAGUELEDGER_BASE_URL` and the credentials of the Authentik,
Google, Apple, GitHub, Facebook, LinkedIn and netID logins (Microsoft and
Discord are commented out). Because the source folder is mounted into the container, the app also loads
`.env` at start-up; values set in `docker-compose.yml` win. To be sure a
variable reaches every part of the app (and `python -m app.migrate`), add it
to the `environment:` block of the `app` service.

### Step 3: Start with Docker Compose

```bash
docker compose up -d
```

This starts the local development stack:

- Web application (runs `python -m app.migrate`, then uvicorn with `--reload`)
- MySQL 8 database (in-memory `tmpfs`, data is lost when the container stops)
- phpMyAdmin for database management
- Mailpit for email testing

The compose stack runs with `LEAGUELEDGER_ENV=development` and seeds demo data.
It is meant for local work, not for production; see
[Docker Deployment](../deployment/docker.md) for production settings.

### Step 4: Access the Application

Once the containers are running, you can access:
- LeagueLedger web interface at `http://localhost:8000`
- phpMyAdmin at `http://localhost:8001`
- Mailpit (email testing) at `http://localhost:8025`

## Option 2: Manual Installation

For development or if you prefer not to use Docker, you can install LeagueLedger manually.

### Step 1: Clone the Repository

```bash
git clone https://github.com/christianlouis/LeagueLedger.git
cd LeagueLedger
```

### Step 2: Create a Virtual Environment

```bash
python -m venv venv
```

Activate the virtual environment:

=== "Windows"
    ```
    venv\Scripts\activate
    ```

=== "macOS/Linux"
    ```
    source venv/bin/activate
    ```

### Step 3: Install Dependencies

```bash
pip install -r requirements.txt
```

You also need a running PostgreSQL (recommended) or MySQL 8 server with an
empty database and a user that may create tables in it.

### Step 4: Configure Environment Variables

Copy `.env.template` to `.env` and fill in at least these values:

```
LEAGUELEDGER_ENV=development  # use production (default) on a server
SECRET_KEY=  # required in production, min. 32 chars
ADMIN_EMAIL=you@example.com

# Database: either a complete URL ...
DATABASE_URL=postgresql://leagueledger:secret@localhost:5432/leagueledger
# ... or the parts (DB_DRIVER=mysql is the default, port 3306 / 5432)
# DB_DRIVER=postgresql
# DB_HOST=localhost
# DB_PORT=5432
# DB_NAME=leagueledger
# DB_USER=leagueledger
# DB_PASS=secret

# Email configuration
MAIL_USERNAME=your-email@example.com
MAIL_PASSWORD=your-email-password
MAIL_FROM=noreply@example.com
MAIL_PORT=587
MAIL_SERVER=smtp.example.com
MAIL_STARTTLS=True
MAIL_SSL_TLS=False
MAIL_FROM_NAME=LeagueLedger
```

`DATABASE_URL` wins over the `DB_*` values. `postgresql://` URLs use the
psycopg 3 driver, `mysql://` URLs use PyMySQL. All options are described in the
[Configuration Guide](configuration.md).

Export the variables into your shell before running the commands below, for
example `set -a; . ./.env; set +a` on macOS/Linux. `python -m app.migrate`
does not read `.env` at all, and the app reads it only after the database
settings and a few base-URL values have already been taken from the
environment, so a value that exists only in `.env` can be missed.

### Step 5: Initialize the Database

```bash
python -m app.migrate
```

This creates all tables (or brings an existing database up to date) with
Alembic. See [Database migrations](../development/database-migrations.md).

### Step 6: Run the Application

```bash
uvicorn app.main:app --reload
```

`--reload` is for local development only. The production image runs
`python -m app.migrate` and then
`uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips "$FORWARDED_ALLOW_IPS" --workers "$WEB_CONCURRENCY"`
without `--reload` (see [Docker Deployment](../deployment/docker.md)).

The application should now be accessible at `http://localhost:8000`.

## Verifying the Installation

After installation, check that LeagueLedger is working:

1. `curl -s http://localhost:8000/healthz` answers `{"status": "ok"}` once the
   migrations are done and the database answers (`503` with
   `{"status": "starting"}` or `{"status": "database_unavailable"}` otherwise).
2. Open `http://localhost:8000` in your browser.
3. Sign in with the first admin account (see below), or register a new account.
   Registration sends a verification mail, so SMTP (or Mailpit) must work.

### First admin account

A fresh install has **no default credentials**. Set `ADMIN_EMAIL` (and optionally
`ADMIN_PASSWORD`, min. 12 characters) before the first start. On startup, if no
admin exists yet, LeagueLedger creates that account, or promotes an existing user
with that email. Without `ADMIN_PASSWORD` a random password is generated and printed
**once** to the application log. The same email can also sign in via Authentik/OIDC.

Demo users and teams (with well-known passwords) are only seeded with
`LEAGUELEDGER_SEED_DEMO=true` **and** `LEAGUELEDGER_ENV=development`.

!!! warning "Production start-up checks"
    With `LEAGUELEDGER_ENV=production` (the default) the app refuses to start without a
    `SECRET_KEY` of at least 32 characters. Generate one with
    `python -c "import secrets; print(secrets.token_urlsafe(48))"`.

## Next Steps

- [Configuration Guide](configuration.md): Configure LeagueLedger for your specific needs
- [Quick Start Guide](quick-start.md): Get started with using LeagueLedger
- [Social Login Setup](../integrations/social-login.md): Set up authentication with social media providers