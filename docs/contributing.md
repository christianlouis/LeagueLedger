# Contributing

Contributions are welcome: bug reports, fixes, features and documentation.
The repository is <https://github.com/christianlouis/LeagueLedger>; issues
and pull requests go there.

## Set up a development environment

LeagueLedger is a FastAPI application with Jinja templates and SQLAlchemy.
Use Python 3.13, the version of the Docker image and of CI.

```bash
git clone https://github.com/christianlouis/LeagueLedger.git
cd LeagueLedger
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
```

To run the app you need a database. The simplest way is Docker Compose, which
starts the app with MySQL, phpMyAdmin and Mailpit:

```bash
cp .env.template .env      # then edit it
docker compose up -d       # app on http://localhost:8000
```

Running the app outside Docker works too: point `DATABASE_URL` (or the `DB_*`
variables) at a MySQL or PostgreSQL database, set
`LEAGUELEDGER_ENV=development` (so no production `SECRET_KEY` is needed), then

```bash
python -m app.migrate
uvicorn app.main:app --reload
```

For a first admin account set `ADMIN_EMAIL` before the first start; see
[User Management](administration/user-management.md#the-first-admin). More
setup options are in [Installation](getting-started/installation.md) and
[Configuration](getting-started/configuration.md).

## Tests

```bash
python -m pytest -q tests/unit
```

The unit and view tests need no database server: they run against an
in-memory SQLite database, and `tests/unit/conftest.py` sets
`LEAGUELEDGER_ENV=test` and a fixed `SECRET_KEY`. CI runs them with coverage
and fails below 20 %:

```bash
python -m pytest -q tests/unit --cov=app --cov-report=term
```

Tests marked `postgres` need a PostgreSQL server and are skipped unless
`LL_TEST_POSTGRES_URL` is set, for example
`postgresql://postgres@127.0.0.1:5432/postgres`.

When you add a route that is protected by a role, add it to `b_requests()` in
`tests/unit/views/test_rbac_matrix.py`, which checks that no role can reach
another league's data. See [Roles and Permissions](administration/roles-and-permissions.md#tests).
More on the test layout in [Testing](development/testing.md).

## Lint

The project uses [Ruff](https://docs.astral.sh/ruff/), pinned in
`requirements-dev.txt`. The configuration is in `pyproject.toml`:

- target `py313`, line length 120;
- rules `E`, `F`, `I` (import order) and `B` (bugbear);
- `E501` (line length) and `E712` (`Column == True`, the SQLAlchemy idiom)
  are ignored;
- FastAPI markers such as `Depends`, `Form` and `Query` are allowed as default
  arguments;
- a few older files have per-file ignores that are meant to be removed, not
  extended.

```bash
ruff check .
```

## Other checks that CI runs

| Check | What to do locally |
| --- | --- |
| **Tailwind CSS** | The stylesheet `app/static/css/tailwind.min.css` is prebuilt and committed. After adding or changing Tailwind classes in templates or scripts, run `./scripts/build-css.sh` (needs Node) and commit the result. |
| **Translations** | German is the default language. Every `_("…")` text in a template needs a German translation in `app/i18n/locales/de/LC_MESSAGES/messages.po`, written with *du*, never *Sie*. `tests/unit/test_i18n_complete.py` checks this. |
| **Migrations** | Schema changes go into a new Alembic revision; never edit an existing one. CI migrates empty and legacy databases on MySQL 8 and PostgreSQL and runs `alembic check`. See [Database Migrations](development/database-migrations.md). |
| **Docker image** | Pull requests build the image without publishing it (workflow `docker-build.yml`). Check `Dockerfile` changes with `docker build .`. |
| **Docs** | The *Docs* workflow runs `mkdocs build --strict` when `docs/` or `mkdocs.yml` change (see below). |

## Documentation

The documentation is built with MkDocs and the Material theme and published
on Read the Docs. Build it locally before you open a pull request that touches
`docs/` or `mkdocs.yml`:

```bash
pip install -r docs/requirements.txt && mkdocs build --strict
```

`--strict` turns warnings, such as a link to a page that does not exist, into
errors. `mkdocs serve` gives a live preview on <http://127.0.0.1:8000>. Every
new page must also be added to `nav` in `mkdocs.yml`. Use relative links to
`.md` files.

## Where to start

Read [Architecture](development/architecture.md) first: it shows the parts
of the app, the request path, the permission model and the background jobs.
[Backend Development](development/backend-dev.md) walks through adding a
route and a database change, [Frontend Development](development/frontend-dev.md)
covers templates, the CSP rules, Tailwind and translations.

## Pull requests

1. Open or pick an issue on
   [GitHub](https://github.com/christianlouis/LeagueLedger/issues) and
   mention it in the pull request.
2. Create a branch from `main`; one topic per pull request.
3. Add or update tests and documentation with the code change.
4. Run the tests, `ruff check .` and, for docs changes, the strict docs build.
5. Open the pull request against `main`. The *Python tests* workflow runs the
   Tailwind check, Ruff, pytest and the MySQL/PostgreSQL migration jobs; the
   Docker build and, for documentation changes, the *Docs* workflow run as
   well. All of them must pass.

Pushes to `main` and `develop` and `v*` tags publish a Docker image.
Deployment to production is a separate, manual workflow and not part of a
pull request. The workflows are described in
[Testing](development/testing.md#continuous-integration).

Never commit secrets: `.env` stays local, `.env.template` only holds empty
values or examples.

## Reporting bugs and security issues

Report bugs as GitHub issues with the steps to reproduce, what you expected
and what happened. Leave out personal data and secrets (API keys, tokens,
passwords) from logs and screenshots.
