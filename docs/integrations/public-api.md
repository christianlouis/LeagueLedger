# Public API v1

A stable JSON API for pub websites, apps, scripts and AI assistants (the MCP
server builds on it). Base address: `https://app.leagueledger.net/api/v1`.

* **Reading needs no key.** Everything the API returns without a key is also
  public on the league pages: tables, played nights with their results,
  planned nights.
* **An API key** raises the rate limit and unlocks writes (plan a quiz night,
  create winner cards). Every key belongs to exactly one league.
* The older `/api/public/…` endpoints (used by the WordPress plugin) stay as
  they are. New integrations should use v1.
* Machine-readable schema: `/openapi.json`.

## Keys

Quizmasters, publicans and admins create keys on **Quizmaster → API keys**
(`/quizmaster/api-keys`). The key is shown once; only a SHA-256 hash is stored.
Send it as a header:

```
Authorization: Bearer ll_1a2b3c4d_…
```

| Scope | Allows |
| --- | --- |
| `read` | always included: authenticated reads, `/me`, higher limit |
| `nights:write` | plan quiz nights in the key's league |
| `cards:write` | create the winner cards of a night and download them as PDF |

Rules:

* A key acts with the rights its creator has **at the moment of the call**:
  admins everything in the league; quizmasters at their venues (or the whole
  league); publicans at their venue. If the creator loses the role or the
  account is deactivated or deleted, the key stops working at once
  (`401 invalid_key`).
* A key never speaks for another league: every call with a key on another
  league's URL is refused with `403 key_league_mismatch`, also reads.
* Keys can expire (30, 90 or 365 days) or run until revoked. People see and
  revoke their own keys; admins see and revoke every key of a league.
  At most 10 active keys per person and league.
* Creating and revoking keys, and nights planned through the API, are written
  to the admin audit log (`/admin/audit`).
* Keys are for servers and scripts. Don't put one into a public web page;
  browsers can call the read endpoints without a key (`Access-Control-Allow-Origin: *`).

## Rate limits

| Caller | Limit |
| --- | --- |
| no key | 60 requests per minute and IP |
| with key | 600 requests per minute and key |
| wrong key | 20 failed attempts per minute and IP, then `429` |

Responses carry `X-RateLimit-Limit` and `X-RateLimit-Remaining`; a `429`
carries `Retry-After` (seconds). The limits are counted per app instance, so
with several replicas the effective limit can be a little higher.

Caching: anonymous responses are `Cache-Control: public, max-age=60` with
`Access-Control-Allow-Origin: *`; responses to a key are
`private, no-store`. Successful responses send `Vary: Authorization`. A `401`
carries `WWW-Authenticate: Bearer realm="leagueledger"`.

## Errors

Always JSON `{"error": "<code>"}`:

| Status | Codes |
| --- | --- |
| 400 | `missing_venue`, `missing_name`, `in_past`, `too_long` |
| 401 | `key_required`, `invalid_key` |
| 403 | `missing_scope`, `not_allowed`, `key_league_mismatch`, `frozen` (the pub's subscription ended; no new nights) |
| 404 | `unknown_league`, `unknown_night`, `no_cards` |
| 409 | `night_exists` (body also has `night`) |
| 422 | invalid parameters or body (FastAPI's `detail` format) |
| 429 | `rate_limited` |

## Endpoints

### `GET /api/v1/`
Index with links. `authenticated` says whether a valid key was sent.

### `GET /api/v1/me` (key)
The key's `name`, `prefix`, `scopes`, `created_at`, `expires_at`, its
`league` (`name`, `slug`) and `rate_limit_per_minute`.

### `GET /api/v1/leagues`
Active leagues: `name`, `slug`, `publisher`, `pub` (`name`, `slug`, `city`,
`website`, `url`) and `url`.

### `GET /api/v1/leagues/{slug}`
League plus `description`, `placement_points`, `seasons`, `current_season`,
`venues` (venues with played nights) and `calendar_url` (ICS).

### `GET /api/v1/leagues/{slug}/standings`
Team, guest and player tables, the same as the league page.
Parameters: `timeframe` (`season`, `week`, `month`, `all`), `season` (id),
`stage` (`full`, `halfway`), `venue`, `limit` (1–200).
Players who hide their points are not listed.

### `GET /api/v1/leagues/{slug}/nights`
`when=upcoming` (default; planned nights from today, soonest first) or
`when=past` (played, published nights, newest first, with `teams` and
`winners`). Also `venue`, `limit` (1–100, default 20), `offset`.

Every night: `id`, `name`, `date`, `time` (`HH:MM` or `null`), `start`
(ISO 8601 with the Berlin offset), `venue`, `status` (`planned` or
`played`), `url` (night page).

### `GET /api/v1/leagues/{slug}/nights/{id}`
One night. Played nights add `results`: `team_id`, `team`, `placement`,
`quiz_points`, `league_points`, `rounds`, `tiebreak`.
Drafts, cancelled nights and setup-wizard trial nights are `404`, and so is
a night of another league.

### `POST /api/v1/leagues/{slug}/nights` (`nights:write`)

```json
{"date": "2027-01-14", "time": "19:30", "name": "Pub Quiz", "venue": "Irish Rover", "quizmaster": "Alex"}
```

| Field | Required | Notes |
| --- | --- | --- |
| `date` | yes | `YYYY-MM-DD`, today or later, at most about three years ahead (`400 in_past` / `400 too_long`). |
| `time` | no | `HH:MM`; without it the night has no start time. |
| `name` | yes | 1–200 characters. |
| `venue` | in a league without pub | Max 200 characters. Ignored in a pub's own league (the pub's name is used). |
| `quizmaster` | no | Public quizmaster name, max 100 characters. |

Plans one night (status `planned`, like the season plan). `time` and
`quizmaster` are optional. In a pub's own league the venue is always the
pub's name. Answers `201` with the night. If the venue already has a night
that day (also a cancelled one), it answers `409 night_exists` with that
night, so a retried call never plans two nights. Dates in the past or more
than three years ahead are refused.

### `POST /api/v1/leagues/{slug}/nights/{id}/winner-cards` (`cards:write`)
Creates the night's four winner cards (1st, 2nd, 3rd, estimate question) if
they don't exist yet and returns them: `prize`, `title`, `code`,
`redeem_url`, `qr_image_url`, `expires_at`, `bound_team`, `uses`,
`max_uses`, plus `pdf_url`. Calling it again returns the same cards. Same
rights as printing the cards on the quizmaster page; not for trial nights.

### `GET /api/v1/leagues/{slug}/nights/{id}/winner-cards.pdf` (`cards:write`)
The existing cards as printable business cards (A4). `lang=de|en`.
`404 no_cards` until the cards were created.

## Examples

Replace `app.leagueledger.net` with your own instance when you self-host.

```bash
API=https://app.leagueledger.net/api/v1

# Read without a key
curl -s "$API/leagues"
curl -s "$API/leagues/irish-rover/standings?timeframe=season&limit=10"
curl -s "$API/leagues/irish-rover/nights?when=past&limit=5"

# Check a key
curl -s "$API/me" -H "Authorization: Bearer $LEAGUELEDGER_KEY"

# Plan a night (nights:write)
curl -s -X POST "$API/leagues/irish-rover/nights" \
  -H "Authorization: Bearer $LEAGUELEDGER_KEY" -H "Content-Type: application/json" \
  -d '{"date": "2027-01-14", "time": "19:30", "name": "Pub Quiz"}'

# Create the winner cards of night 412 and download them as PDF (cards:write)
curl -s -X POST "$API/leagues/irish-rover/nights/412/winner-cards" \
  -H "Authorization: Bearer $LEAGUELEDGER_KEY"
curl -s -o cards.pdf "$API/leagues/irish-rover/nights/412/winner-cards.pdf?lang=en" \
  -H "Authorization: Bearer $LEAGUELEDGER_KEY"
```
