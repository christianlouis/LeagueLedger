# Testing

LeagueLedger uses [pytest](https://docs.pytest.org/). The tests live in
`tests/unit/` and run without any external service: SQLite in memory stands
in for the database, and network calls (SMTP, OAuth, Stripe, wallets,
webhooks) are replaced by fakes. A few test groups additionally run against
real MySQL and PostgreSQL servers in CI.

## Running the tests

```bash
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest -q tests/unit
```

Useful variants:

```bash
python -m pytest -q tests/unit/views/test_public_api_v1.py     # one file
python -m pytest -q tests/unit -k night_mail                   # by name
python -m pytest -q tests/unit --cov=app --cov-report=term     # with coverage
ruff check .                                                   # lint, as in CI
```

`tests/unit/conftest.py` sets `LEAGUELEDGER_ENV=test`, a fixed `SECRET_KEY`
and `LEAGUELEDGER_BASE_URL=http://testserver` before the app is imported, so
the production start-up checks do not get in the way.

## Layout

| Path | What |
| --- | --- |
| `tests/unit/test_*.py` | Domain logic, configuration, security, migrations, i18n, PWA |
| `tests/unit/views/` | HTTP-level tests of the routers with FastAPI's `TestClient` |
| `tests/unit/views/conftest.py` | Shared fixtures for the view tests |
| `tests/unit/sample_data.py` | Sample rows for the database copy tests |
| `tests/pg_smoke_plugin.py` | pytest plugin that runs the SQLite-based view tests on PostgreSQL |
| `scripts/migration_ci.py` | Helper for the migration CI jobs (assert state, dump schema, build a legacy database) |

## Fixtures

The view tests do not start the whole application. `tests/unit/views/conftest.py`
provides:

* `session_factory`: an in-memory SQLite engine (`StaticPool`, so every
  session sees the same database) with all tables created from
  `app.models.Base.metadata`;
* `db_session`: one session on it, for arranging data;
* `client`: a small FastAPI app with `SessionMiddleware`,
  `SecurityHeadersMiddleware`, the static files and a set of routers. Each
  router's `get_db` is overridden to use the test database. A helper route
  `/_test/login/{user_id}` puts a user into the session, so a test can act
  as that user:

```python
def test_league_page(client, db_session):
    league = League(name="Rover League", slug="rover")
    db_session.add(league)
    db_session.commit()

    client.get("/_test/login/1")
    response = client.get("/leagues/rover")
    assert response.status_code == 200
```

Many test modules define their own `client` fixture with exactly the routers
and fakes they need (see for example `test_public_api_v1.py` or
`test_rbac_matrix.py`). Tests that need the real application import
`app.main` and use `TestClient(main.app)` without a `with` block, so the
startup hook (database connection, background loops) does not run.

## Tests that guard conventions

Some tests protect rules that are easy to break by accident:

* `test_i18n_complete.py`: every `_()` string in the templates has a German
  translation, placeholders survive translation, no formal "Sie".
* `test_migrate.py`: the Alembic path on SQLite files, a single head, models
  and migrations agree.
* `test_module_imports.py`: every module imports cleanly (import order).
* `test_docker_workflow_policy.py`: pull requests never publish an image.
* `test_rbac_matrix.py`: who may call which page, across leagues and roles.
* `test_security_headers.py`, `test_security_endpoints.py`: CSP, origin check
  and access control.

## Database-specific tests

Tests marked `postgres` need a PostgreSQL server and are skipped otherwise:

```bash
LL_TEST_POSTGRES_URL=postgresql://postgres@127.0.0.1:5432/postgres \
  python -m pytest -q -m postgres tests/unit
```

With `LL_TEST_MYSQL_URL` set as well, the MySQL → PostgreSQL copy test reads
from a real MySQL server.

To run the view tests on PostgreSQL instead of SQLite, load the plugin:

```bash
LL_TEST_POSTGRES_URL=postgresql://postgres@127.0.0.1:5432/postgres \
  PYTHONPATH=tests python -m pytest -q -p pg_smoke_plugin tests/unit/views
```

The plugin turns every `create_engine("sqlite…")` of a test into a fresh,
empty PostgreSQL database and drops it after the test.

## Continuous integration

`.github/workflows/python-tests.yml` runs on every push to `main`, on pull
requests against `main` and on demand. Its jobs:

| Job | What it does |
| --- | --- |
| `tailwind-css` | Rebuilds `app/static/css/tailwind.min.css` with `scripts/build-css.sh` and fails if the committed file is stale |
| `ruff` | `ruff check` with the version pinned in `requirements-dev.txt` |
| `pytest` | `python -m pytest -q tests/unit --cov=app` on Python 3.13; fails below 20 % coverage; the coverage report is uploaded as an artifact |
| `migrations-mysql` | Against MySQL 8.0: migrate an empty database twice (second run must change nothing), `alembic check`, stamp a pre-Alembic database without schema changes, repair production drift, report orphan rows |
| `migrations-postgres` | Against PostgreSQL 16: two `python -m app.migrate` processes at once (advisory lock), `alembic check`, the `postgres`-marked tests, the copy tool from a seeded MySQL 8, and the view tests on PostgreSQL via `pg_smoke_plugin` |

A few view tests are deselected in the PostgreSQL run because they write data
that PostgreSQL's constraints reject on purpose; the list is in the workflow.

The other workflows in `.github/workflows/`:

| Workflow | When | What it does |
| --- | --- | --- |
| `docs.yml` (*Docs*) | Pushes and pull requests that touch `docs/`, `mkdocs.yml` or `.readthedocs.yaml` | `mkdocs build --strict` |
| `docker-build.yml` | Pushes to `main` and `develop`, `v*` tags, pull requests against `main` | Builds the image; publishes it only for pushes and tags, never for a pull request (`tests/unit/test_docker_workflow_policy.py` guards this) |
| `deploy-on-main.yml` | Manual only | Triggers the production deployment |

## Writing tests

* Put tests for a view into `tests/unit/views/`, tests for domain logic next
  to the others in `tests/unit/`.
* Build only the routers you need on a test app, override `get_db`, and log
  in through the session.
* Replace network clients with fakes: many modules expose a module-level hook
  for this (for example `resolver` and `transport` in
  `app/views/pub_webhooks.py`).
* A schema change needs a test run of `tests/unit/test_migrate.py`; see
  [Database Migrations](database-migrations.md).
