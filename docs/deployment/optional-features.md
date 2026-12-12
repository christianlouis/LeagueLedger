# Optional Features

LeagueLedger runs with a database, SMTP and a handful of required settings
(see [Production Setup](production.md#required-configuration)). Everything on
this page is optional: a feature stays **off and invisible** until its
variables are set, and switching it on needs a restart (or a rollout) of the
app. All variables are also listed in
[Configuration](../getting-started/configuration.md).

## Overview

| Feature | Switched on by | Needs besides the variables | Details |
| --- | --- | --- | --- |
| Social and OIDC logins | `<PROVIDER>_CLIENT_ID` / `_SECRET` (Apple: four values) | An app registered at each provider | [Social Login](../integrations/social-login.md) |
| Web Push notifications | `VAPID_PUBLIC_KEY` + `VAPID_PRIVATE_KEY` | The night-mail job for "results are out" | [below](#web-push-notifications) |
| Mail after the quiz night | the scheduled job `python -m app.night_mail` | SMTP | [Night Mail](night-mail.md) |
| Score sheet photos | `ANTHROPIC_API_KEY` | Outbound HTTPS to the Anthropic API (or a gateway) | [below](#reading-score-sheet-photos) |
| Error monitoring | `SENTRY_DSN` | A Sentry or GlitchTip project | [below](#error-monitoring-sentry) |
| Paid table bookings | `STRIPE_SECRET_KEY` (+ optional `STRIPE_WEBHOOK_SECRET`) | A Stripe account | [Table Booking](../integrations/table-booking.md) |
| Wallet passes | `APPLE_WALLET_*` and/or `GOOGLE_WALLET_*` | Apple Pass Type ID certificate / Google Wallet issuer | [Wallet Passes](../integrations/wallet-passes.md) |
| Pub domains | `CUSTOM_DOMAINS_ENABLED` (+ `CUSTOM_DOMAIN_PROXY_SECRET`) | DNS and TLS for the pub hostnames | [Pub Showcase](../integrations/pub-showcase.md#own-domain) |
| Pub groups | `PUB_GROUPS_ENABLED` | – | [below](#pub-groups) |
| MCP server | `MCP_ENABLED` | Public `https` base URL | [MCP Server](../integrations/mcp.md) |
| Inbound results webhook | `LEAGUELEDGER_RESULTS_WEBHOOK_SECRET` | A sender (e.g. Quizarium) | [Quiz Results Webhook](../integrations/quiz-results-webhook.md) |
| Subscription entitlements | `LEAGUELEDGER_ENTITLEMENTS_SECRET` (or the results secret) | A shop that sends them | [Entitlements](../integrations/entitlements.md) |
| Night answers | `NIGHT_ANSWERS_ENABLED`, `NIGHT_ANSWERS_URL`, secret | A Quizarium endpoint | [Night Answers](../integrations/night-answers.md) |

Always on, nothing to configure: the [calendar feed](#calendar-feed), the
[installable web app](#installable-web-app-pwa), the
[Public API](../integrations/public-api.md), the
[embed widget and WordPress plugin](../integrations/embed-and-wordpress.md)
and [outbound webhooks](../integrations/outbound-webhooks.md) (each pub
enters its own receivers).

## Web Push notifications

Players switch push on per device in their profile. They then get:

* **Results are out**: after a published night they played (they are on the
  night's player list and their team has a result). Sent by the night-mail job
  (`python -m app.night_mail`), once per player and night, not for nights older
  than `PUSH_MAX_AGE_DAYS` (default 2) and never between 23:00 and 08:00
  (`TZ_LOCAL`); the next run after 08:00 sends them.
* **Join request** (captains only): right away, sent by the web app when
  somebody asks to join their team.

Setup:

```bash
docker run --rm ghcr.io/christianlouis/leagueledger:sha-<commit> python -m app.push --generate-keys
# VAPID_PUBLIC_KEY=BK...
# VAPID_PRIVATE_KEY=x1...
```

Set both values in the web app **and** the night-mail job. `VAPID_SUBJECT` is
the contact the push services see; it defaults to `mailto:` + `ADMIN_EMAIL`.
Keep the key pair: a new pair invalidates every existing subscription and the
players have to switch push on again.

Notes:

* Browsers only allow push on `https` origins (and `localhost`). On iPhones,
  push works only after the site was added to the home screen.
* The server only sends to the push services of the major browsers
  (`fcm.googleapis.com`, `push.services.mozilla.com`, `*.push.apple.com`,
  `*.notify.windows.com`); other endpoints are refused. Allow outbound HTTPS
  to them.
* At most 10 devices per user. Only the endpoint, the browser keys and a
  shortened user agent are stored; a subscription is deleted when the user
  switches push off, deletes the account, or the push service reports it gone.
* The browser talks to `GET /push/config`, `POST /push/subscribe` and
  `POST /push/unsubscribe` (signed-in users, same-origin only).

## Reading score sheet photos

With `ANTHROPIC_API_KEY` set, the quizmaster result form gets a "photograph
the score sheet" button. The photo is decoded, rotated, shrunk to at most
2048 px, re-encoded as JPEG without EXIF data and sent to the Claude API,
which returns the team names and round scores. They only prefill the form;
nothing is saved until the quizmaster saves. The photo is not stored.

| Variable | Default | Meaning |
| --- | --- | --- |
| `ANTHROPIC_API_KEY` | – | Enables the feature. |
| `SCORE_SHEET_MODEL` | `claude-sonnet-5-5` | Model id. |
| `SCORE_SHEET_EFFORT` | `low` | `low`, `medium`, `high`, `xhigh` or `max`. Higher is slower; `low` is enough to transcribe a table. |
| `ANTHROPIC_BASE_URL` | Anthropic API | Read by the Anthropic SDK. Set it to use an Anthropic-compatible gateway such as a LiteLLM proxy; the gateway must pass through image input, `output_config.effort` and JSON-schema structured output. |

Limits: photos up to 10 MB (JPEG, PNG, WebP, HEIC), 10 scans and 30 decoded
photos per user per hour, at most two photos decoded at the same time per
process. The API call times out after 55 seconds without retries, so set the
proxy read timeout to at least 60 seconds.

## Error monitoring (Sentry)

Off while `SENTRY_DSN` is empty; then the SDK is not initialised at all.

| Variable | Default | Meaning |
| --- | --- | --- |
| `SENTRY_DSN` | – | Project DSN (Sentry or a compatible server such as GlitchTip). |
| `SENTRY_ENVIRONMENT` | value of `LEAGUELEDGER_ENV` | Environment tag. |
| `SENTRY_TRACES_SAMPLE_RATE` | `0` | Share of requests sent as performance traces (`0.0`–`1.0`). `0` sends errors only. |
| `SENTRY_RELEASE` | – | Read by the Sentry SDK itself; tags events with a version. |

Privacy: `send_default_pii` is off and request bodies and local variables are
never attached. A `before_send` hook (`app/monitoring.py`) also removes
cookies, form and JSON bodies, query strings, credential headers
(`Authorization`, `Cookie`, API keys, webhook signatures), tokens in URL paths
(QR codes, invitations, reset links) and the bound values of SQL errors, and
reduces user data to the internal user id. The startup log shows
`Sentry error monitoring enabled (environment=...)` when it is active.

## Calendar feed

Every active league has a public iCalendar feed at
`/leagues/<slug>/calendar.ics`, linked on the league page, the season plan
and in the Public API (`calendar_url`). It covers the nights from 60 days
ago to two years ahead: planned nights, cancelled ones (as
`STATUS:CANCELLED`, so subscribed calendars remove them) and published nights
with results, at most 500 events, as Europe/Berlin local time. No drafts, no
player or quizmaster data. Responses are cacheable for 5 minutes.

```bash
curl -s https://app.leagueledger.net/leagues/<slug>/calendar.ics | head
```

Feed URLs and event ids are built from `LEAGUELEDGER_BASE_URL`, so set it
before people subscribe; changing it later creates duplicate entries in
subscribed calendars.

## Installable web app (PWA)

LeagueLedger serves a Web App Manifest (`/manifest.webmanifest`) and a
service worker (`/sw.js`), so players can add it to their home screen and
scan QR codes while the connection is weak. The service worker caches only
static files and two offline pages (`/offline`, `/offline/scan`); no league
data or personal page is stored on the device. Each deploy that changes a
cached file installs a fresh cache.

Nothing to configure. Requirements: `https` (service workers do not run on
plain `http`, except `localhost`), and a proxy or CDN that does not cache
`/sw.js` and `/manifest.webmanifest` (the app sends `Cache-Control: no-cache`
for both, and the manifest varies by language).

## Pub groups

`PUB_GROUPS_ENABLED=true` lets admins group pubs (for example a chain or a
regional cup) at `/admin/pub-groups`. Each group gets a joint table at
`/leaderboard/groups/<slug>`. Off by default.

## Outbound connections

Depending on the features you enable, the app and the jobs connect to:

| Feature | Destination |
| --- | --- |
| Mail | your SMTP server |
| Social logins | the identity providers (Apple, Google, Microsoft, ...; Authentik/OIDC: your `AUTHENTIK_CONFIG_URL` host) |
| Score sheet photos | `api.anthropic.com` or `ANTHROPIC_BASE_URL` |
| Web Push | the browser push services listed above |
| Apple Wallet | `api.push.apple.com` (HTTP/2) |
| Google Wallet | `oauth2.googleapis.com`, `walletobjects.googleapis.com` |
| Stripe | `api.stripe.com` |
| Sentry | the host in `SENTRY_DSN` |
| Night answers | `NIGHT_ANSWERS_URL` |
| Outbound webhooks | the receivers the pubs enter (public `https` addresses only) |
