# Roadmap

This page shows where LeagueLedger stands against its original roadmap and
what is still open. The status of each item is taken from the code in the
repository, not from plans. Open work, priorities and dates are tracked on
GitHub:

- Umbrella roadmap issue:
  <https://github.com/christianlouis/LeagueLedger/issues/144>
- [Milestones](https://github.com/christianlouis/LeagueLedger/milestones) and
  [open issues](https://github.com/christianlouis/LeagueLedger/issues)

What already exists is summarised by area in the [Changelog](../changelog.md).

## Earlier findings, now resolved

The roadmap started from a code review. Its findings have been dealt with:

| Finding | Now |
| --- | --- |
| Teams, QR sets, nights and leaderboards were global records | Everything belongs to a league; pubs run leagues; role grants are per league, venue or pub |
| Schema changes were split between `app/db.py` and `app/db_migrations.py` | Alembic is the only path for schema changes; `app/db_migrations.py` is frozen and only used once for pre-Alembic databases ([Database Migrations](database-migrations.md)) |
| Thin tests that mocked SQLAlchemy chains | View tests run against a real (SQLite) database, with PostgreSQL and MySQL jobs in CI ([Testing](testing.md)) |
| QR redemptions did not reliably record who redeemed | Every redemption is a row in `qr_redemptions` (user, team, points, time) |

## Status by milestone

Legend: **Done** = in the code and documented; **Partly** = the core is
there, some acceptance criteria are open; **Open** = not started in the code.

| # | Milestone | Status |
| --- | --- | --- |
| 1 | Multi-league foundation | Done |
| 2 | League administration | Done |
| 3 | Data isolation and permissions | Done |
| 4 | Migration cleanup | Done |
| 5 | Release hardening | Done |
| 6 | QR trust and security | Partly |
| 7 | Engagement layer | Partly |
| 8 | Integrations and automation | Partly |
| 9 | Analytics and reporting | Partly |
| 10 | Platform, MCP and AI operator | Partly |

### 1. Multi-league foundation: done

`League` model with a default league created by the baseline revision;
teams, QR sets, QR codes and nights belong to a league; lists, tables and
redemption choices are filtered by league.

### 2. League administration: done

Admins create, edit, archive, restore and delete leagues and their seasons
(`/admin/leagues`, [League Management](../administration/league-management.md)).
Pub publicans set up their own pub and league with the setup wizard
(`/quizmaster/setup`).

### 3. Data isolation and permissions: done

Roles per league, venue and pub (quizmaster, venue publican, pub publican)
with extra rights for quizmasters; every check goes through helpers that read
these grants. `tests/unit/views/test_rbac_matrix.py` tests cross-league access
route by route. See [Architecture](architecture.md#authentication-and-permissions)
and [Roles and Permissions](../administration/roles-and-permissions.md).

### 4. Migration cleanup: done

One approach (Alembic), run as its own step before the app starts, serialised
by a database lock. CI migrates empty, pre-Alembic and drifted databases on
MySQL 8 and PostgreSQL 16 and runs `alembic check`.

### 5. Release hardening: done

CI runs Ruff, pytest with a coverage floor, the Tailwind check, the migration
jobs, the strict docs build and the Docker build; pull requests never publish
an image. Health probes (`/livez`, `/healthz`), optional Sentry, and a
production checklist in [Production Setup](../deployment/production.md).

### 6. QR trust and security: partly

Done: unguessable codes (256 bits), expiry, multi-use codes with a hard
limit, one redemption per team and per user, rate limits on scanning,
`qr_redemptions` as the audit trail (visible in the admin area), winner cards
bound to a night and a team, and the admin audit log.

Open:

- Rotating or dynamic QR codes (issue #96).
- QR usage statistics as a report (issue #98).
- A review workflow for suspicious redemptions.

### 7. Engagement layer: partly

Done: seasons with halfway standings, a player table, rank
tiers, the mail after the quiz night, Web Push "results are out", and Wallet
passes for teams (#180).

Open:

- Rewards catalog and a redemption flow from points to rewards (issue #166).
- Team communication and announcements beyond the pub news (issues #75, #92).

### 8. Integrations and automation: partly

Done: outbound webhooks per pub with signed deliveries and retries (#231),
ICS calendar feed per league, CSV exports, the public API v1, an embeddable
league table and WordPress plugin, and the installable PWA with an offline
scan queue (#181).

Open:

- Built-in Slack or Discord notifications (issue #170). Until then, pubs can
  point an outbound webhook at an automation service.

### 9. Analytics and reporting: partly

Done: the admin dashboard with user, team and night statistics, health
endpoints and optional Sentry monitoring.

Open:

- Admin reports for operational views (issue #23).
- Cohort and retention analytics and report templates (issues #174, #175).

### 10. Platform, MCP and AI operator: partly

Done: public API v1 with scoped keys and rate limits (#177), the MCP server
with its own OAuth server and read/write tools (#178), the admin audit log
(#64), backup and restore instructions
([Backup & Recovery](../deployment/backup-recovery.md)), and the API
documentation ([API Reference](api-reference.md)).

Open:

- An in-app AI operator experience built on the MCP tools, with explicit
  guardrails (issue #179). Today, MCP clients such as Claude act through the
  same permission checks as the user who connected them.

## Known technical debt

Smaller items found while documenting the code, not tracked as milestones:

- `app/schemas.py` (Pydantic models) and the dependencies `requires_login` /
  `requires_admin` in `app/utils/auth.py` are not used by any route.
- `user_points` and `event_attendees` are no longer written; they only take
  part in the data export and account deletion.
- `pyproject.toml` still has per-file Ruff ignores for older files that are
  meant to be removed.
- `scripts/compile_translations.py` refers to a `babel.cfg` that does not
  exist; translations are maintained by hand (see
  [Frontend Development](frontend-dev.md#translations-i18n)).
- Rate limits are counted per process, not across replicas
  ([Scaling](../deployment/scaling.md)).
