# Changelog

This page summarises what LeagueLedger can do today, grouped by area, and
which database revisions belong to it. It is put together from the Alembic
revisions in `migrations/versions/`, the [Roadmap](development/roadmap.md) and
the feature pages of this documentation. It does not list versions or dates
per change.

The detailed history, one entry per change with its discussion, is the list
of merged pull requests on GitHub:
<https://github.com/christianlouis/LeagueLedger/pulls?q=is%3Amerged>.
Tagged releases are on the
[releases page](https://github.com/christianlouis/LeagueLedger/releases);
the multi-league foundation shipped as
[v0.2.0](https://github.com/christianlouis/LeagueLedger/releases/tag/v0.2.0).

## Database revisions

Every schema change since the switch to Alembic is a revision. Apart from
`0003`, which repairs older databases, they only widen the schema (new tables,
columns or indexes, or a column that becomes nullable), and they skip what
already exists. Run them with `python -m app.migrate`
(see [Database Migrations](development/database-migrations.md)).

| Revision | Change |
| --- | --- |
| `0001_baseline` | Frozen snapshot of the schema from before Alembic. |
| `0002_user_language` | `users.language`: preferred UI and mail language. |
| `0003_align_legacy_schema` | Adds indexes, foreign keys and a unique constraint that older databases were missing; orphan rows are reported, not deleted. |
| `0004_invitation_links` | Shareable invitation links without an e-mail address. |
| `0005_pub_showcase` | Pub showcase page: social links, feed posts, own domain. |
| `0006_pub_news` | News on the pub page, Instagram profile embed. |
| `0007_ranks_guests_quiz_sets` | Rank tiers and guest list per league, question set per night. |
| `0008_table_booking` | Table booking: seat plan tables and bookings. |
| `0009_pub_seat_plan_image` | Optional seat plan picture. |
| `0010_league_changes` | Log of changes to a league's scoring rules. |
| `0011_winner_cards` | Winner cards per quiz night (prize, bound team, join by request). |
| `0012_pub_entitlements` | Pub plan and subscription status from the shop. |
| `0013_night_mail` | Opt-in and delivery log for the mail after the quiz night. |
| `0014_admin_audit` | Audit log of administrative actions. |
| `0015_pg_case_insensitive_unique` | PostgreSQL: case-insensitive unique indexes, as MySQL already had. |
| `0016_wallet_passes` | Apple/Google Wallet team passes and devices. |
| `0017_api_keys` | API keys for the public API v1 (only hashes are stored). |
| `0018_mcp_oauth` | OAuth clients, codes and grants for the MCP server. |
| `0019_pub_webhooks` | Outbound webhooks per pub with a delivery outbox. |
| `0020_pub_lead_language` | Lead language (`de`/`en`) per pub. |
| `0021_push_subscriptions` | Web Push opt-in per device. |
| `0022_pub_white_label` | White label: app name, colours and font per pub, demo pubs, home pub per player. |

## Leagues, seasons and results

- Several leagues per installation; teams, QR sets, codes and nights belong to
  a league. Admins create, archive and restore leagues
  ([League Management](administration/league-management.md)).
- Quiz nights with results entered by hand, as points per round in score
  sheet mode, or from a photo of the score sheet read by Claude
  ([Quizmaster Results](user-guide/quizmaster.md)).
- Results delivered by a signed webhook from Quizarium, and the night's
  answers read back from Quizarium
  ([Quiz Results Webhook](integrations/quiz-results-webhook.md),
  [Night Answers](integrations/night-answers.md)).
- Configurable league points per placement, estimate question as tiebreaker,
  drafts and publishing, a change log per night and per league.
- Seasons with halfway standings, a player table that follows players across
  teams, player check-in by QR code, rank tiers and guest lists
  ([Seasons & Player Table](user-guide/seasons-and-players.md)).
- Season plan with recurring nights, moving, cancelling and an ICS calendar
  feed ([Event Management](administration/event-management.md)).
- Recognising the same team under different spellings, merging duplicates
  with aliases ([Team Management](administration/team-management.md)).
- Certificates, CSV exports, a TV page per league.

## QR codes and winner cards

- Unguessable codes, limits per team and per user, multi-use codes, expiry,
  rate limits and a redemption audit trail.
- Winner cards per quiz night that register the placed team and let its
  players join it ([QR Code Management](administration/qr-code-management.md)).

## Pubs

- Pubs with their own publicans, pub groups and a setup wizard for new pubs.
- Showcase page, news, social media kit and own domains
  ([Pub Showcase](integrations/pub-showcase.md)).
- Table booking with optional Stripe tickets
  ([Table Booking](integrations/table-booking.md)).
- Plans and subscriptions from the shop; a paused league keeps its history
  ([Entitlements](integrations/entitlements.md)).
- Winners image for social media in the pub's colours
  ([Winners Image](user-guide/share-images.md)).

## Roles, accounts and security

- Roles per league, venue and pub (quizmaster, publican) with a permission
  matrix that is tested route by route
  ([Roles and Permissions](administration/roles-and-permissions.md)).
- Invitations by e-mail or link.
- No default credentials: the first admin comes from `ADMIN_EMAIL`; the app
  refuses to start in production without a strong `SECRET_KEY`.
- Audit log of administrative actions with data minimisation and retention.
- Data export and account deletion for users; opt-in for every mail.
- Social login with several providers
  ([Social Login](integrations/social-login.md)).
- German and English user interface.

## Integrations

- Public API v1 with API keys, older public JSON, iframe embed and WordPress
  plugin ([Public API](integrations/public-api.md),
  [Embed](integrations/embed-and-wordpress.md)).
- Outbound webhooks per pub
  ([Outbound Webhooks](integrations/outbound-webhooks.md)).
- MCP server for AI assistants such as Claude ([MCP](integrations/mcp.md)).
- Wallet passes for teams ([Wallet Passes](integrations/wallet-passes.md)).
- Mail after the quiz night ([Night Mail](deployment/night-mail.md)) and Web
  Push notifications; installable as a PWA.

## Operations

- Alembic migrations run before the app starts, tested in CI on MySQL 8 and
  PostgreSQL, including a copy tool from MySQL to PostgreSQL
  ([PostgreSQL & Replicas](deployment/postgresql.md)).
- Health endpoints for Kubernetes probes, optional Sentry monitoring.
- Docker image built in CI; deployment to production is a manual step
  ([Docker Deployment](deployment/docker.md)).
