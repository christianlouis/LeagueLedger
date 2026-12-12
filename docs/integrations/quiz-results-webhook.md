# Quiz results webhook (inbound)

LeagueLedger accepts the results of a quiz night from external systems such as
[Quizarium](https://github.com/christianlouis/quizarium) (quizarium#96). Every
delivery books the quiz points of the teams of one event; LeagueLedger derives
placements and league points from them (see [League scoring](#league-scoring)). LeagueLedger
does **not** depend on Quizarium: quizmasters without it use the
[manual result form](../user-guide/quizmaster.md); both paths feed the same
leaderboard.

## Endpoint

```
POST /api/v1/results
Content-Type: application/json
X-LeagueLedger-Timestamp: <unix seconds>
X-LeagueLedger-Signature: sha256=<hex HMAC>
```

The endpoint is disabled (`503 webhook_disabled`) until a secret is configured:

```
LEAGUELEDGER_RESULTS_WEBHOOK_SECRET=<long random string>
```

Several comma-separated secrets are accepted at the same time so keys can be
rotated without downtime (`new-secret,old-secret`).

## Signature

```
signed_payload = <X-LeagueLedger-Timestamp> + "." + <raw request body bytes>
signature      = "sha256=" + hex(HMAC_SHA256(secret, signed_payload))
```

* Sign the exact bytes you send. Do not re-serialise the JSON after signing.
* The timestamp must be within **300 seconds** of the server clock (replay protection).
* Comparison is constant-time.

Example (Node):

```js
const body = JSON.stringify(payload);
const ts = Math.floor(Date.now() / 1000).toString();
const sig = 'sha256=' + crypto.createHmac('sha256', secret).update(`${ts}.${body}`).digest('hex');
await fetch(`${base}/api/v1/results`, {
  method: 'POST',
  headers: {'Content-Type': 'application/json', 'X-LeagueLedger-Timestamp': ts, 'X-LeagueLedger-Signature': sig},
  body,
});
```

Example (shell; signs the file byte for byte, including a trailing newline):

```bash
BASE=https://leagueledger.example.org
TS=$(date +%s)
SIG="sha256=$( { printf '%s.' "$TS"; cat body.json; } | openssl dgst -sha256 -hmac "$SECRET" | sed 's/^.*= //')"
curl -sS -X POST "$BASE/api/v1/results" -H 'Content-Type: application/json' \
  -H "X-LeagueLedger-Timestamp: $TS" -H "X-LeagueLedger-Signature: $SIG" --data-binary @body.json
```

Example (Python):

```python
import hashlib, hmac, json, time, urllib.request

body = json.dumps(payload).encode()
ts = str(int(time.time()))
sig = "sha256=" + hmac.new(secret.encode(), ts.encode() + b"." + body, hashlib.sha256).hexdigest()
request = urllib.request.Request(f"{base}/api/v1/results", data=body, method="POST", headers={
    "Content-Type": "application/json", "X-LeagueLedger-Timestamp": ts, "X-LeagueLedger-Signature": sig})
print(urllib.request.urlopen(request).read())
```

## Payload (contract v1)

Machine-readable: [`quiz-results.schema.json`](quiz-results.schema.json) (JSON Schema 2020-12).

```json
{
  "event_id": "quizarium-live-8f3c2a",
  "source": "quizarium",
  "league": "irish-rover",
  "venue": "Irish Rover",
  "name": "Pub Quiz #12",
  "date": "2026-11-27T20:00:00+01:00",
  "quizmaster": {"name": "Alex", "email": "alex@example.com"},
  "results": [
    {"team_name": "Quizzly Bears", "points": 48.5, "players": ["Anna", "Ben", "Chris"]},
    {"team_name": "Trivia Newton John", "points": 45},
    {"team_id": 17, "points": 45}
  ]
}
```

| Field | Required | Notes |
|---|---|---|
| `event_id` | yes | Stable sender-side ID of the quiz night (max 120 chars). |
| `source` | no | Sender name, default `quizarium`. `manual` is reserved. |
| `league` | yes | Slug of an **active** league (matched in lower case). Unknown, inactive or a pub group's joint league → `422 unknown_league`. Leagues are created by an admin; they are never created by the webhook. |
| `venue` | yes | Venue name. A "venue league" (e.g. *Irish Rover*) collects all quizmasters hosting there; the leaderboard can filter by venue. |
| `name`, `date` | yes | Title and start (ISO 8601). Stored as venue-local time. |
| `quizmaster` | no | Shown on the leaderboard; `email` links a LeagueLedger user if one exists. |
| `quiz_set` | no | Question set played that night, e.g. `"117"` (max 40 chars, a leading `#` is dropped). The same set may run on several nights; teams see on their page which sets they already know, and the season plan warns when a planned set was already played. Omitted: a planned night keeps the set from the season plan. |
| `results[]` | yes | 1–200 entries. `team_id` (must be in the league) or `team_name` (case-insensitive match in the league, created if new). `points` ≥ 0 are the **quiz points** the team scored that night. `rank` is accepted but **ignored**: the placement is always derived from `points` (competition ranking 1, 2, 2, 4). `score` is optional and informational only. `players` (optional, up to 20 names of at most 100 characters) feeds the individual player table: each listed player gets the team's league points for that night; omit it to leave the night's players untouched, send `[]` to clear them. `rounds` (optional, up to 20 non-negative numbers) are the points per round; when sent they must add up to `points` (otherwise `422 invalid_results` with `sum_mismatch`). `tiebreak` (optional, ≥ 0) is the deviation in the estimate question: on equal `points` the smaller deviation takes the better placement, a team with a deviation beats one without. A team may appear only once. |

Unknown extra fields are ignored (forward compatible). `description`
(optional, max 2,000 characters) is stored as the night's description.

If players already checked in at the venue that day (which opens a night
before the results exist), the first delivery fills that night instead of
creating a second one, so attendance and results stay together. Every
delivery that creates, changes or re-publishes a night also triggers the
pub's [outbound webhooks](outbound-webhooks.md). Webhook nights are always
published.

The public night page (`/leaderboard/nights/<id>`) shows `rounds` per team,
the average of all teams per round and each team's difference to it. The
questions themselves never come through this webhook; checked-in players read
them live from Quizarium, see [night-answers.md](night-answers.md).

## Idempotency

The key is `(source, event_id)`.

| Situation | Response |
|---|---|
| First delivery | `201 {"status": "created", ...}` |
| Same key, identical payload (retry) | `200 {"status": "duplicate", ...}`; nothing changes |
| Same key, changed payload (correction) | `200 {"status": "updated", ...}`; all results of the event are **replaced** |
| Same key, different league | `409 event_id_bound_to_other_league` |
| New key, but the league is paused (pub subscription ended) | `403 {"status": "frozen", "error": "league_frozen", "league": "<slug>"}`; corrections of existing nights still work |

Senders should therefore retry on network errors and `5xx` with backoff, and
send the **complete** result list every time (not deltas).

Success body:

```json
{
  "status": "created",
  "event_id": "quizarium-live-8f3c2a",
  "leagueledger_event_id": 42,
  "league": "irish-rover",
  "results": [
    {"team_id": 3, "team_name": "Quizzly Bears", "rank": 1, "points": 48.5, "league_points": 10},
    {"team_id": 4, "team_name": "Trivia Newton John", "rank": 2, "points": 45.0, "league_points": 8},
    {"team_id": 17, "team_name": "Les Quizerables", "rank": 2, "points": 45.0, "league_points": 8}
  ]
}
```

`rank` is the placement computed by LeagueLedger, `points` the quiz points as
sent, `league_points` the points awarded by the league's placement table at the
time of the response.

## League scoring

League points are awarded **by placement** per quiz night; quiz points are only
the tiebreaker (like goal difference in football).

* Placement per quiz night from the quiz points, highest first. On equal quiz
  points the smaller estimate deviation (`tiebreak`) wins. Teams that are
  still equal share the placement and both get its league points; the next
  placement is skipped (1, 2, 2, 4).
* Only **published** nights count. Nights saved as a draft in the
  quizmaster form stay out of the tables, the public API and the embed;
  webhook deliveries are always published.
* Placement table per league (`leagues.placement_points`, JSON list). Default:

  | Placement | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 and below |
  |---|---|---|---|---|---|---|---|---|
  | League points | 10 | 8 | 6 | 5 | 4 | 3 | 2 | 1 (participation) |

  The last entry applies to every lower placement. Entries must be ≥ 0 and must
  not increase; an invalid table falls back to the default.
* League table order: league points ↓, total quiz points ↓, wins (1st places) ↓,
  team name. Teams equal on all criteria share the rank.
* QR-code points are shown in their own column and **do not** affect the
  ranking by default. With `leagues.qr_points_tiebreaker = true` they become
  the tiebreaker right after the total quiz points.
* Changing the table or the switch re-computes the whole league table,
  including past quiz nights.

## Errors

All errors are JSON: `{"status": "error", "error": "<code>", "detail": ...}`.

| HTTP | `error` | Retry? |
|---|---|---|
| 401 | `missing_signature`, `invalid_timestamp`, `stale_timestamp`, `invalid_signature` | no (fix clock/secret) |
| 403 | `league_frozen` (body `status` is `frozen`) | no, until the subscription is active again |
| 409 | `event_id_bound_to_other_league` | no |
| 413 | `payload_too_large` (> 256 KiB) | no |
| 422 | `invalid_payload` (schema; `detail` is the list of validation errors), `unknown_league`, `invalid_results` (`detail` is a string such as `duplicate_team:<name>`, `unknown_team_id:<id>`, `sum_mismatch:<name>`, `negative_points:<name>`) | no |
| 503 | `webhook_disabled` | yes, after configuration |

## Security notes

* The HMAC secret is the only credential; keep it out of source control.
* The webhook never creates leagues and can only reference teams of the target
  league (no cross-league writes).
* Events booked by a webhook are read-only in the quizmaster form; corrections
  are sent as a new delivery with the same `event_id`.
