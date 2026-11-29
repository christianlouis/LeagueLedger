# Quiz results webhook (inbound)

LeagueLedger accepts the results of a quiz night from external systems such as
[Quizarium](https://github.com/christianlouis/quizarium) (quizarium#96). Every
delivery books league points and ranks for the teams of one event. LeagueLedger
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

Example (shell):

```bash
TS=$(date +%s)
SIG="sha256=$(printf '%s.%s' "$TS" "$(cat body.json)" | openssl dgst -sha256 -hmac "$SECRET" -hex | cut -d' ' -f2)"
curl -X POST "$BASE/api/v1/results" -H 'Content-Type: application/json' \
  -H "X-LeagueLedger-Timestamp: $TS" -H "X-LeagueLedger-Signature: $SIG" --data-binary @body.json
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
  "quizmaster": {"name": "Christian", "email": "christian@example.com"},
  "results": [
    {"team_name": "Quizzly Bears", "rank": 1, "points": 10, "score": 48.5},
    {"team_name": "Trivia Newton John", "rank": 2, "points": 8, "score": 45},
    {"team_id": 17, "points": 6}
  ]
}
```

| Field | Required | Notes |
|---|---|---|
| `event_id` | yes | Stable sender-side ID of the quiz night (max 120 chars). |
| `source` | no | Sender name, default `quizarium`. `manual` is reserved. |
| `league` | yes | Slug of an **active** league. Unknown → `422 unknown_league`. Leagues are created by an admin; they are never created by the webhook. |
| `venue` | yes | Venue name. A "venue league" (e.g. *Irish Rover*) collects all quizmasters hosting there; the leaderboard can filter by venue. |
| `name`, `date` | yes | Title and start (ISO 8601). Stored as venue-local time. |
| `quizmaster` | no | Shown on the leaderboard; `email` links a LeagueLedger user if one exists. |
| `results[]` | yes | 1–200 entries. `team_id` (must be in the league) or `team_name` (case-insensitive match in the league, created if new). `points` ≥ 0 are the **league points** booked. `rank` optional, derived from points with competition ranking (1, 1, 3) if omitted. `score` is the raw quiz score, informational. A team may appear only once. |

Unknown extra fields are ignored (forward compatible).

## Idempotency

The key is `(source, event_id)`.

| Situation | Response |
|---|---|
| First delivery | `201 {"status": "created", ...}` |
| Same key, identical payload (retry) | `200 {"status": "duplicate", ...}`; nothing changes |
| Same key, changed payload (correction) | `200 {"status": "updated", ...}`; all results of the event are **replaced** |
| Same key, different league | `409 event_id_bound_to_other_league` |

Senders should therefore retry on network errors and `5xx` with backoff, and
send the **complete** result list every time (not deltas).

Success body:

```json
{
  "status": "created",
  "event_id": "quizarium-live-8f3c2a",
  "leagueledger_event_id": 42,
  "league": "irish-rover",
  "results": [{"team_id": 3, "team_name": "Quizzly Bears", "rank": 1, "points": 10.0}]
}
```

## Errors

All errors are JSON: `{"status": "error", "error": "<code>", "detail": ...}`.

| HTTP | `error` | Retry? |
|---|---|---|
| 401 | `missing_signature`, `invalid_timestamp`, `stale_timestamp`, `invalid_signature` | no (fix clock/secret) |
| 409 | `event_id_bound_to_other_league` | no |
| 413 | `payload_too_large` (> 256 KiB) | no |
| 422 | `invalid_payload` (schema, with `detail`), `unknown_league`, `invalid_results` (e.g. duplicate team, foreign `team_id`) | no |
| 503 | `webhook_disabled` | yes, after configuration |

## Security notes

* The HMAC secret is the only credential; keep it out of source control.
* The webhook never creates leagues and can only reference teams of the target
  league (no cross-league writes).
* Events booked by a webhook are read-only in the quizmaster form; corrections
  are sent as a new delivery with the same `event_id`.
