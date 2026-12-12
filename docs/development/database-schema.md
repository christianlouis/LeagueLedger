# Database Schema

All tables are SQLAlchemy models in `app/models.py`, on one declarative
`Base`. The schema itself is created and changed only by Alembic revisions in
`migrations/versions/` (see [Database Migrations](database-migrations.md)).

## Supported databases

| Database | Status |
| --- | --- |
| **PostgreSQL** | Supported (psycopg 3 driver). The target for production, see [PostgreSQL & Replicas](../deployment/postgresql.md). CI tests version 16. |
| **MySQL 8** | Supported (PyMySQL driver). Still the default when only `DB_*` variables are set (`DB_DRIVER=mysql`), and what `docker-compose.yml` starts. CI tests 8.0. A `mariadb://` URL is mapped to the same driver, but MariaDB is not tested. |
| **SQLite** | Only for unit tests and quick local experiments. The migration lock is a no-op on SQLite; do not use it with several processes or in production. |

The connection comes from `DATABASE_URL` or `DB_DRIVER` + `DB_HOST`,
`DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASS` (`app/db.py`). The engine uses
`pool_pre_ping` and `hide_parameters=True`, so bound values (e-mail addresses,
token hashes) never show up in error messages.

## Entity overview

The core relations:

* `leagues` 1–n `teams`, `seasons`, `events` (quiz nights), `qr_sets`, `qr_codes`
* `users` n–m `teams` through `team_membership`
* `events` 1–n `event_results` (one row per team) and `event_players`
* `qr_codes` 1–n `qr_redemptions`
* `pubs` 1–n `leagues` (house league, `leagues.pub_id`), `pub_tables`,
  `pub_news`, `pub_publicans`, `pub_webhooks`
* `pub_tables` × `events` → `table_bookings`
* `pub_groups` n–m `pubs` through `pub_group_members`; a group league has
  `leagues.pub_group_id`
* `users` 1–n `league_quizmasters`, `venue_publicans`, `pub_publicans`
  (the role grants)

League tables are not stored. They are computed on every request from
`event_results` and the league's scoring rules, plus `qr_redemptions` for QR
points, so a change to the rules also changes past tables (that is why
`league_changes` exists).

A **league** is the central unit: teams, seasons, quiz nights (`events`), QR
codes, quizmaster grants and API keys all belong to one league. A **pub**
(venue) can run leagues; inside a league, a venue is also identified by its
name (`events.location`, `league_quizmasters.venue`, `venue_publicans.venue`).

## Tables by area

### Accounts

| Table | Model | Purpose |
| --- | --- | --- |
| `users` | `User` | Accounts: login data, profile, `display_name` (public name), `is_admin`, `is_active`, `is_verified`, language, privacy settings (JSON), night-mail consent, home pub (`home_pub_id`) |
| `oauth_accounts` | `OAuthAccount` | Social logins linked to a user |
| `system_settings` | `SystemSettings` | One row; `setup_completed` |
| `user_points`, `event_attendees` | `UserPoints`, `EventAttendee` | Legacy per-user points and attendance records: no code writes them any more, they are only included in the data export and removed with the account. Check-ins and player lists are `event_players` |

### Leagues, teams and quiz nights

| Table | Model | Purpose |
| --- | --- | --- |
| `leagues` | `League` | Name, unique `slug`, scoring rules (`placement_points`, `qr_points_tiebreaker`, `result_rounds`), rank tiers, guest rule, optional `pub_id` / `pub_group_id` |
| `seasons` | `Season` | Date range per league, optional `halfway_date`; unique `(league_id, name)` |
| `teams` | `Team` | Belongs to a league; unique `(league_id, name)`; `is_public`, `is_open` (join without approval), optional `owner_id` |
| `team_aliases` | `TeamAlias` | Other spellings of a team name in a league (used when results come in) |
| `team_membership` | `TeamMembership` | User ↔ team, with `is_captain` / `is_admin` |
| `team_join_requests` | `TeamJoinRequest` | Pending join requests with a token for approve/deny links |
| `events` | `Event` | A quiz night. `status` (`planned`, `draft`, `published`, `cancelled`), `location` = venue name, `source` + `external_id` unique for webhook deliveries |
| `event_results` | `EventResult` | Rank, points, per-round scores of one team at one night |
| `event_players` | `EventPlayer` | Who played for which team at a night (check-in, QR scan, quizmaster list) |
| `event_changes`, `league_changes` | `EventChange`, `LeagueChange` | Change history of results and scoring rules |

### QR codes and achievements

| Table | Model | Purpose |
| --- | --- | --- |
| `qr_sets` | `QRSet` | Groups of codes |
| `qr_codes` | `QRCode` | A code with points and use limits; winner cards are codes with a `prize`, bound to a night and, after the first scan, to a team |
| `qr_redemptions` | `QRRedemption` | Every redemption; the leaderboard sums this table |
| `team_achievements` | `TeamAchievement` | Achievements earned by teams |

### Roles

| Table | Model | Purpose |
| --- | --- | --- |
| `league_quizmasters` | `LeagueQuizmaster` | Quizmaster role in a league, optionally for one venue |
| `venue_publicans` | `VenuePublican` | Publican of a venue inside a league |
| `pub_publicans` | `PubPublican` | Publican of a pub (all of its leagues) |
| `invitations`, `invitation_sends` | `Invitation`, `InvitationSend` | Role invitations (token stored as hash) and the send log for the daily cap |

See [Roles and Permissions](../administration/roles-and-permissions.md) for
how these rows are evaluated.

### Pubs

| Table | Model | Purpose |
| --- | --- | --- |
| `pubs` | `Pub` | Venue: showcase texts, custom domain, booking mode and prices, seat plan picture, plan/subscription state, lead language, white-label look (`app_name`, `theme_*`), demo flag |
| `pub_news` | `PubNews` | News items on the showcase |
| `pub_tables`, `table_bookings` | `PubTable`, `TableBooking` | Seat plan and bookings per night (Stripe session id, payout state) |
| `pub_groups`, `pub_group_members` | `PubGroup`, `PubGroupMember` | Pub networks with a joint table (`PUB_GROUPS_ENABLED`) |
| `venue_brands` | `VenueBrand` | Colours and logo for a venue's share images |
| `pub_webhooks`, `webhook_deliveries` | `PubWebhook`, `WebhookDelivery` | Outbound webhooks and their delivery outbox |

Pictures (`pubs.seat_plan_image`, `venue_brands.logo_png`) are stored in the
database as `LargeBinary` and loaded `deferred`, so lists of pubs stay light.
Profile pictures are the exception: they are files on disk (see
[Scaling](../deployment/scaling.md)).

### Integrations and delivery logs

| Table | Model | Purpose |
| --- | --- | --- |
| `api_keys` | `ApiKey` | Public API keys (SHA-256 hash, prefix, scopes, expiry), one league each |
| `mcp_oauth_clients`, `mcp_oauth_codes`, `mcp_oauth_grants` | `McpOAuth*` | OAuth clients, codes and tokens (hashed) of the MCP server |
| `wallet_passes`, `wallet_devices` | `WalletPass`, `WalletDevice` | Apple/Google Wallet passes and registered Apple devices |
| `push_subscriptions`, `push_deliveries` | `PushSubscription`, `PushDelivery` | Web Push endpoints and the "results are out" log |
| `night_mail_deliveries` | `NightMailDelivery` | One row per (user, night): makes the night mail idempotent |
| `admin_audit` | `AdminAudit` | Administrative actions (who, what, when, changed fields) |
| `alembic_version` | – | Current Alembic revision |

## Conventions

* **Delete behaviour**: newer foreign keys declare `ondelete="CASCADE"` (child
  rows that make no sense without the parent, e.g. bookings of a night) or
  `SET NULL` (references to a user who did something, e.g. `created_by`).
  Older keys have no `ondelete` rule.
* **Secrets are hashed**: API keys, invitation tokens, booking tokens, OAuth
  codes and tokens are stored as hashes only.
* **Case-insensitive names**: on PostgreSQL, revision `0015` adds unique
  indexes on `lower(...)` (prefix `uq_ci_`) that mirror MySQL's
  case-insensitive collation. They are not in the models.
* **Timestamps** are naive `DateTime`. Quiz night times are the venue's local
  time (Europe/Berlin); bookkeeping times such as `hold_until`, `created_at`
  of the newer tables and every API-key, MCP, wallet and push timestamp are
  UTC. A few older logs (`qr_redemptions.redeemed_at`, `event_changes`,
  `league_changes`) use the server's local time so they read like the quiz
  night. Check the comment on the column before comparing times.

## Migrations

| Revision | Change |
| --- | --- |
| `0001_baseline` | Schema at the switch to Alembic, plus the default league |
| `0002_user_language` | `users.language` |
| `0003_align_legacy_schema` | Repairs missing indexes, foreign keys and unique constraints of old installs |
| `0004_invitation_links` | Link invitations without an e-mail address |
| `0005_pub_showcase`, `0006_pub_news` | Pub showcase and news |
| `0007_ranks_guests_quiz_sets` | Rank tiers, guest rule, quiz sets |
| `0008_table_booking`, `0009_pub_seat_plan_image` | Table booking and seat plan picture |
| `0010_league_changes` | Scoring change history |
| `0011_winner_cards` | Winner cards (`qr_codes.prize`, `bound_team_id`, `join_by_request`) |
| `0012_pub_entitlements` | Pub plans and subscriptions |
| `0013_night_mail` | Night mail consent and deliveries |
| `0014_admin_audit` | Admin audit log |
| `0015_pg_case_insensitive_unique` | PostgreSQL-only `lower()` unique indexes |
| `0016_wallet_passes` | Wallet passes |
| `0017_api_keys` | API keys |
| `0018_mcp_oauth` | MCP OAuth tables |
| `0019_pub_webhooks` | Outbound webhooks |
| `0020_pub_lead_language` | `pubs.lead_language` |
| `0021_push_subscriptions` | Web Push |
| `0022_pub_white_label` | `pubs.app_name`, `pubs.theme_*`, `pubs.is_demo`, `users.home_pub_id` |

`alembic history` prints the same list from the files. To inspect a live
schema, use `alembic current` and your database's own tools.
