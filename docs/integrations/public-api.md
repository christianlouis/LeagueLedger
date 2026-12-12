# Public API v1

A stable, versioned JSON API for leagues, seasons, league tables, quiz nights
and teams (#177). Read-first: everything the website shows publicly can be
read without a token; a personal API token adds what *your account* may see
and do (drafts of your own venue, planning nights, winner cards).

The same operations are available to AI assistants through the
[MCP server](mcp.md). The older `/api/public/...` endpoints
([embed and WordPress](embed-and-wordpress.md)) keep working unchanged.

Base URL: `https://<your LeagueLedger>/api/v1`

## Authentication

Create a token on **Profile → API tokens** (`/settings/api-tokens`):

* **Name**, e.g. "Claude Desktop" or "club website".
* **Permissions**: *Read only* (`read`) or *Read and write* (`read,write`).
* **League** (optional): pins the token to one league. A pinned token cannot
  read or write anything of another league, not even public data (`403
  league_not_in_token_scope`).
* **Valid for** 30, 90 or 365 days, or until revoked.

The token (`llp_…`, 256 bits) is shown **once**; LeagueLedger stores only its
SHA-256 hash, a short prefix for the list, its name, scopes, league and when it
was last used. Revoke a token on the same page; revoked and expired tokens
stop working at once, and so do all tokens of a deactivated account.

```bash
curl -H "Authorization: Bearer $LL_TOKEN" https://leagueledger.example/api/v1/me
```

Rules:

* No `Authorization` header: anonymous, public data only.
* An `Authorization` header with an unknown, revoked or expired token is
  **refused** with `401` (`invalid_token`, `token_revoked`, `token_expired`,
  `user_inactive`). It never silently falls back to anonymous.
* The API never reads the session cookie: being logged in in the browser
  grants nothing here, and these routes are exempt from the cookie CSRF check.

## Permissions

A token can never do more than its user can do on the website. What a call
may do is the intersection of the token's scope, its optional league and the
user's roles:

| What | Anonymous | `read` token | `write` token |
|---|---|---|---|
| Active leagues, seasons, tables (teams, players), teams | ✓ | ✓ | ✓ |
| Published nights with results, planned nights | ✓ | ✓ | ✓ |
| Draft and cancelled nights | – | only at venues where the user enters or corrects results (quizmaster, publican, admin) | same |
| Plan a quiz night (`POST …/nights`) | – | – | quizmaster/publican of that venue, admins |
| Winner cards of a night (`POST …/winner-cards`) | – | – | whoever may enter or correct that night's results |

Never returned, to anyone: e-mail addresses, accounts, team members, the
players of a night, players who keep their points private (the player table
follows the [privacy rules](../user-guide/seasons-and-players.md) of the website: typed-in
names are shortened to "Anna M."), pub-group leagues, setup-wizard trial
nights. A night you may not see answers `404`, not `403`, so its existence is
not revealed either.

## Rate limits

Fixed one-minute windows, counted in the database so all replicas share one
counter:

| Caller | Limit | Setting |
|---|---|---|
| Anonymous, per client IP | 60 requests/minute | `API_RATE_LIMIT_ANONYMOUS` |
| Per token | 120 requests/minute | `API_RATE_LIMIT_TOKEN` |

Every response carries `X-RateLimit-Limit`, `X-RateLimit-Remaining` and
`X-RateLimit-Reset` (seconds). Over the limit: `429 {"error": "rate_limited"}`
with `Retry-After`. MCP requests count against the same token bucket.

## Errors

`{"error": "<code>", "detail": …}` with a matching status: `401`
(authentication), `403` (`insufficient_scope`, `forbidden`,
`league_not_in_token_scope`, `frozen`), `404` (`unknown_league`,
`unknown_night`, `unknown_team`), `409` (`night_exists`), `413`, `422`
(`invalid_payload`, `invalid_status`, `invalid_date`, `date_in_past`, …),
`429`.

## Endpoints

### Read

| Method & path | Returns |
|---|---|
| `GET /api/v1/` | API name, version, whether the call was authenticated |
| `GET /api/v1/me` | token owner's public name, token name, prefix, scopes, league (token required) |
| `GET /api/v1/leagues` | `{"leagues": [{slug, name, description, pub, url}]}` |
| `GET /api/v1/leagues/{slug}` | league + `placement_points`, `venues`, `seasons`, `current_season`, `calendar_url` |
| `GET /api/v1/leagues/{slug}/seasons` | `{"seasons": [{id, name, start_date, end_date, halfway_date}]}` |
| `GET /api/v1/leagues/{slug}/standings` | team table, guests and player table; same shape as `/api/public/leagues/{slug}/standings` |
| `GET /api/v1/leagues/{slug}/nights` | quiz nights, paginated |
| `GET /api/v1/leagues/{slug}/teams` | `{"teams": [{id, name, logo_url, url}]}` |
| `GET /api/v1/nights/{id}` | one night with results |
| `GET /api/v1/teams/{id}` | team page data: standing, record, recent nights |

`standings` parameters: `season` (id or name; `all`, `month`, `week` also
work), `timeframe` (`season`, `month`, `week`, `all`), `stage` (`full` or
`halfway`), `venue`, `limit` (1–200).

`nights` parameters: `status` (`published` default, newest first; `planned`,
soonest first; `draft` and `cancelled` with a token, filtered to the venues
the user runs), `from` / `to` (ISO dates), `limit` (default 50, max 200),
`offset`, `results=true` to include each night's results.

A night:

```json
{
  "id": 42, "name": "Pub Quiz", "status": "published",
  "date": "2026-11-27", "time": "20:00", "venue": "Irish Rover",
  "league": "irish-rover", "quiz_set": "117",
  "url": "https://leagueledger.example/leaderboard/nights/42",
  "results": [
    {"placement": 1, "team": {"id": 7, "name": "Quizzly Bears"},
     "quiz_points": 48.5, "league_points": 10, "rounds": [8, 9, 7, 8, 8, 8.5], "tiebreak": 3}
  ]
}
```

### Write

Need a token with the `write` scope **and** the user's role at the venue.

`POST /api/v1/leagues/{slug}/nights` announces a quiz night in the season
plan (status `planned`, no results; results come later from the quizmaster
form or the [results webhook](quiz-results-webhook.md)):

```bash
curl -X POST https://leagueledger.example/api/v1/leagues/irish-rover/nights \
  -H "Authorization: Bearer $LL_TOKEN" -H 'Content-Type: application/json' \
  -d '{"venue": "Irish Rover", "date": "2027-01-15", "time": "19:30", "name": "Pub Quiz", "quizmaster": "Christian"}'
```

`201` with the night; `409 night_exists` if the venue already has a night that
day; `422 date_in_past` / `date_too_far`; `403 frozen` when the pub's plan is
frozen.

`POST /api/v1/nights/{id}/winner-cards` creates (once) and returns the
night's four [winner cards](../user-guide/quizmaster.md): `prize`, `title`,
`code`, `redeem_url`, `qr_image_url`, `expires_at`, `bound_team`, plus the
`print_url` of the PDF page. The codes are bearer tokens for prizes: treat
the response like the printed cards.

## CORS

Anonymous `GET` responses carry `Access-Control-Allow-Origin: *`, so any
website can show public tables. Tokens are meant for servers, scripts and
assistants; do not put a token into a public web page.
