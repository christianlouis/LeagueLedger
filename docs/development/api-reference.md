# API Reference

LeagueLedger is mostly a server-rendered web app, but it also has a number of
machine-facing endpoints. This page maps the whole HTTP surface. The routers
are wired up in `app/main.py`; the handlers live in `app/views/`.

FastAPI's generated schema is served at `/openapi.json`. It lists every route that is not hidden with
`include_in_schema=False`; the health, PWA, push and a few alias routes are
hidden, so the tables below are the complete map, grouped by purpose.
There is no Swagger UI or ReDoc page (`/docs` and `/redoc` answer 404): both
load their scripts from a CDN, which the Content-Security-Policy does not
allow. Load `/openapi.json` into the API tool of your choice instead.

## Machine-facing APIs

### Public API v1

`/api/v1/…`, JSON, optional API key (`Authorization: Bearer ll_…`), rate
limited per IP or per key. Mounted by `api_v1.install(app)`
(`app/views/api_v1.py`). Full documentation:
[Public API v1 & API Keys](../integrations/public-api.md).

| Method | Path | Notes |
| --- | --- | --- |
| GET | `/api/v1/` | Index with links; tells you whether a key was recognised |
| GET | `/api/v1/me` | Key details (key required) |
| GET | `/api/v1/leagues` | Active leagues |
| GET | `/api/v1/leagues/{slug}` | One league |
| GET | `/api/v1/leagues/{slug}/standings` | League table |
| GET | `/api/v1/leagues/{slug}/nights` | Played and planned nights |
| GET | `/api/v1/leagues/{slug}/nights/{event_id}` | One night with results |
| POST | `/api/v1/leagues/{slug}/nights` | Plan a night (scope `nights:write`) |
| POST | `/api/v1/leagues/{slug}/nights/{event_id}/winner-cards` | Create winner cards (scope `cards:write`) |
| GET | `/api/v1/leagues/{slug}/nights/{event_id}/winner-cards.pdf` | Winner cards as PDF (scope `cards:write`) |

Keys are managed in the UI at `/quizmaster/api-keys` (`app/views/api_keys.py`).

### Inbound webhooks

Inbound webhooks carry no session cookie, so the CSRF origin check does not
apply to them. Each one authenticates the sender itself: the results and
entitlement webhooks with an HMAC-SHA256 signature over timestamp and body
(secrets from the environment, several comma-separated secrets allowed for
rotation), the Stripe webhook with Stripe's signature
(`STRIPE_WEBHOOK_SECRET`), and the PassKit web service with the pass's own
`ApplePass` token.

| Method | Path | Purpose | Docs |
| --- | --- | --- | --- |
| POST | `/api/v1/results` | Quiz results from an external quiz system | [Quiz Results Webhook](../integrations/quiz-results-webhook.md) |
| POST | `/api/v1/entitlements` | Pub subscription status from the shop | [Entitlements](../integrations/entitlements.md) |
| POST | `/api/stripe/webhook` | Stripe events for table bookings | [Table booking](../integrations/table-booking.md) |
| POST/GET/DELETE | `/wallet/apple/v1/…` | Apple PassKit web service (device registration, pass updates, log) | [Wallet Passes](../integrations/wallet-passes.md) |

### Outbound webhooks

Pubs can register their own receivers at `/quizmaster/pubs/{pub_id}/webhooks`.
LeagueLedger then POSTs signed JSON when a night is published or corrected.
Deliveries are queued in the `webhook_deliveries` table and sent by a
background loop in the web process. See
[Outbound Webhooks per Pub](../integrations/outbound-webhooks.md).

### MCP server

Only active with `MCP_ENABLED=true`. `McpDispatchMiddleware`
(`app/mcp_server/app.py`) intercepts these paths before the session, CSRF and
CORS middleware, because they use bearer tokens instead of the session cookie:

| Path | Purpose |
| --- | --- |
| `/mcp` | MCP over Streamable HTTP |
| `/oauth/…` | LeagueLedger's own OAuth server (dynamic client registration, authorize, token) |
| `/.well-known/oauth-authorization-server`, `/.well-known/oauth-protected-resource` | OAuth metadata |
| `/mcp/consent`, `/mcp/connections` | Normal HTML pages: approve a client, list and revoke connections |

See [MCP Server](../integrations/mcp.md).

### Embed, public JSON and calendar feed

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/public/leagues` | Active leagues (older public JSON, used by the WordPress plugin) |
| GET | `/api/public/leagues/{slug}/standings` | Standings as JSON |
| GET | `/embed/leagues/{slug}` | League table as an iframe widget |
| GET | `/embed/pubs/{slug}` | Pub showcase as an iframe widget |
| GET | `/integrations/wordpress/leagueledger.zip` | WordPress plugin download |
| GET | `/leagues/{slug}/calendar.ics` | iCalendar feed: planned nights (cancelled ones flagged) and recent published nights |
| GET | `/leagues/{slug}/tv.json` | Data for the TV view (`/leagues/{slug}/tv`) |

Only `/embed/` paths may be framed by other sites (`app/security_headers.py`).
See [Website Embed, JSON & WordPress](../integrations/embed-and-wordpress.md).

### Health and PWA

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/livez` | Liveness: the process answers, no database access |
| GET | `/healthz` | Readiness: startup finished and the database answers `SELECT 1`; `503` otherwise |
| GET | `/manifest.webmanifest`, `/sw.js` | Web App Manifest and service worker |
| GET | `/offline`, `/offline/scan` | Offline pages cached by the service worker |
| GET/POST | `/push/config`, `/push/subscribe`, `/push/unsubscribe` | Web Push opt-in |

## Page routes

Everything else returns HTML for the browser and relies on the session
cookie. Forms post back to the same app, so every state-changing request has
to pass the origin check (see [Backend Development](backend-dev.md#csrf)).

| Prefix | Module | What it covers |
| --- | --- | --- |
| `/`, `/about`, `/contact`, `/privacy`, `/terms`, `/cookies`, `/impressum` | `pages.py` | Static content pages |
| `/setup` | `setup.py` | First-run setup |
| `/auth/…` | `auth.py` | Login, registration, OAuth login and callbacks, e-mail verification, password reset, profile, data export, account deletion |
| `/login`, `/register`, `/profile`, `/logout`, `/scan` | `convenience.py` | Short redirects to the real pages |
| `/dashboard` | `dashboard.py` | Personal dashboard: own teams with their place in the current season, latest quiz nights, the league table and the code box |
| `/teams/…` | `teams/` | Team list, team page, create, join, leave, join requests |
| `/leaderboard/…` | `leaderboard.py`, `admin_pubs.py` | League tables, night pages, CSV export, share images, pub group tables |
| `/leagues/{slug}…` | `leagues.py` | Public league page, CSV exports, logo, TV view |
| `/pubs/{slug}…` | `pub_pages.py`, `bookings.py` | Pub showcase, seat plan, table booking |
| `/bookings/{token}` | `bookings.py` | A guest's own booking (view, cancel) |
| `/checkin/…` | `checkin.py` | Player check-in for a quiz night |
| `/qr/…`, `/redeem/…` | `qr.py`, `redeem.py` | QR code sets (admin) and redeeming codes |
| `/quizmaster/…` | `quizmaster.py`, `schedule.py`, `pub_setup.py`, `pub_pages.py`, `bookings.py`, `pub_webhooks.py`, `api_keys.py` | Result entry, score sheet scan, season plan, setup wizard, pub page management, bookings, webhooks, API keys, certificates |
| `/invitations/…`, `/invite/…` | `invitations.py` | Send and accept role invitations |
| `/mail/unsubscribe` | `night_mail.py` | Unsubscribe from the night mail (signed token) |
| `/wallet/…` | `wallet.py` | Add and remove Apple/Google Wallet passes |
| `/admin/…` | `admin.py`, `admin_leagues.py`, `admin_pubs.py`, `admin_audit.py` | Admin area: generic model editor, leagues and seasons, pubs, pub groups, audit log |

Who may call which page is described in
[Roles and Permissions](../administration/roles-and-permissions.md).

!!! note "Router order matters"
    `admin.router` has a catch-all `/admin/{model_name}`. The more specific
    admin routers (`/admin/leagues`, `/admin/pubs`, `/admin/pub-groups`,
    `/admin/audit`) are therefore included before it in `app/main.py`. Keep
    that order when you add a new `/admin/...` router.

## Errors

* HTML pages render `error.html` for 404s (custom handler in `app/main.py`).
* API v1 answers JSON errors of the form `{"error": "<code>"}` through its own
  exception handler (`api_error_handler` in `app/views/api_v1.py`); the codes
  are listed in [Public API v1](../integrations/public-api.md#errors).
