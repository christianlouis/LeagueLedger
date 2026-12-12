# Night answers from Quizarium (outbound read, issue #228)

After a quiz night, players who **checked in** at that night (QR code on the
table, or a claimed QR code) can look up the night's questions and the right
answers for **14 days**. Everyone else sees a short hint instead.

The questions belong to Quizarium: Rover question sets are sold as kits, so
LeagueLedger **never stores them**. LeagueLedger asks Quizarium server-side
when a checked-in player opens the page, keeps the answer in process memory
for at most 10 minutes (failures 30 seconds) and nothing in the database.
Each replica has its own cache.

The feature is **off by default**. Until Quizarium has the endpoint below,
leave it off; the night page then shows no questions box at all.

## Configuration (LeagueLedger)

| Variable | Required | Meaning |
|---|---|---|
| `NIGHT_ANSWERS_ENABLED` | yes | `1`/`true` switches the feature on. Anything else = off. |
| `NIGHT_ANSWERS_URL` | yes | Base URL of the Quizarium endpoint, without trailing slash, e.g. `http://quizarium.quizarium.svc:3000/api/leagueledger/v1/night-answers` (in-cluster). LeagueLedger requests `<NIGHT_ANSWERS_URL>/<event_id>`. Only plain `http(s)` URLs without credentials, query or fragment are accepted; otherwise the feature stays off. |
| `NIGHT_ANSWERS_SECRET` | no | HMAC secret for these requests. Without it LeagueLedger signs with the **first** entry of `LEAGUELEDGER_RESULTS_WEBHOOK_SECRET` (the secret Quizarium already shares for the results webhook). |

The feature is active only when the switch is on **and** a valid URL **and** a
secret are present.

## Who sees what (enforced by LeagueLedger)

On `/leaderboard/nights/<id>` (box "Fragen und Antworten") and on
`/leaderboard/nights/<id>/answers`:

| Situation | Shown |
|---|---|
| Feature off, or the night was not delivered by Quizarium (`source` is not `quizarium` or no `event_id`) | Night page: nothing. Answers page: "no questions for this night". |
| Night is a draft or has no published results yet | Hint "available once the results are published" (protects a quiz that is still running). |
| More than 14 days after the night (the night's day plus 14 full days) | Hint "was available for 14 days". |
| Not logged in | Hint with a login link. |
| Logged in, but not checked in at that night | Hint "only players who checked in with the QR code". Players typed in by name by the quizmaster do not count: only rows linked to the account (check-in or QR claim). |
| Logged in and checked in, within 14 days | Night page: link with the remaining days. Answers page: questions and answers, fetched from Quizarium. If Quizarium fails: "could not be loaded, try again". |

Only the last case causes a request to Quizarium. The night page itself never
calls Quizarium. The answers page is sent with `Cache-Control: private,
no-store` and `X-Robots-Tag: noindex, nofollow`.

## Endpoint contract (to build in Quizarium)

```
GET <NIGHT_ANSWERS_URL>/<event_id>
Accept: application/json
User-Agent: LeagueLedger-NightAnswers/1
X-LeagueLedger-Timestamp: <unix seconds>
X-LeagueLedger-Signature: sha256=<hex HMAC_SHA256(secret, timestamp + "." + "night-answers:" + event_id)>
```

* `event_id` is exactly the `event_id` Quizarium sent in the results webhook
  (`quizarium-kit-<32 hex>`, from `eventIdForKit(kitSession)`), URL-encoded as
  one path segment. LeagueLedger stores it as `events.external_id` for nights
  with `source = "quizarium"`.
* There is **no request body**. The signed message is the timestamp, a dot,
  the fixed prefix `night-answers:` and the `event_id`, all UTF-8. The prefix
  keeps these signatures from ever matching a results webhook body.
* Verify like LeagueLedger verifies the results webhook: reject timestamps more
  than **300 seconds** off, compare with `crypto.timingSafeEqual`, accept every
  entry of the comma-separated `LEAGUELEDGER_RESULTS_WEBHOOK_SECRET` (rotation)
  or, if Quizarium introduces one, an own `LEAGUELEDGER_NIGHT_ANSWERS_SECRET`
  that must match LeagueLedger's `NIGHT_ANSWERS_SECRET`.
* LeagueLedger sends **no user data** (no name, e-mail or user ID). Who may see
  the answers is decided by LeagueLedger; Quizarium only checks that the caller
  is LeagueLedger and that the night is over and recent.

### What Quizarium looks up

1. `SELECT kit_session, state, delivered FROM kit_league_deliveries WHERE event_id = ?`
   * no row → `404 {"error": "unknown_event"}`
   * `state` is not `delivered` → `404 {"error": "not_delivered"}` (results not
     in LeagueLedger yet, the quiz may still be running)
   * `delivered` older than **15 days** → `410 {"error": "expired"}`
     (defence in depth; LeagueLedger stops at 14 days after the night's day)
2. Load the kit's rounds as the presenter does (`kit.rounds()` →
   `buildDeck(session, rounds)` in `server/kits/presenter.js`) and map them as
   below. Do **not** include images, Spotify/Deezer links or picture credits;
   the page shows text only.

### Response `200 application/json`

```json
{
  "version": 1,
  "event_id": "quizarium-kit-0123456789abcdef0123456789abcdef",
  "title": {"de": "Rover-Quiz 117", "en": "Rover quiz 117"},
  "rounds": [
    {
      "kind": "general",
      "title": {"de": "Allgemeinwissen", "en": "General knowledge"},
      "questions": [
        {"n": 1, "question": {"de": "Hauptstadt von Irland?", "en": "Capital of Ireland?"},
         "answer": "Dublin", "accepted": ["Baile Átha Cliath"]},
        {"n": 9, "question": {"de": "Bonusfrage …", "en": "Bonus question …"},
         "answer": "…", "bonus": 2}
      ]
    },
    {
      "kind": "music",
      "title": {"de": "Musik", "en": "Music"},
      "questions": [{"n": 1, "question": {"de": "Titel 1", "en": "Track 1"}, "answer": "U2 — One"}]
    },
    {
      "kind": "estimate",
      "title": {"de": "Schätzfrage", "en": "Estimate"},
      "questions": [{"n": 1, "question": {"de": "Wie hoch ist …?", "en": "How high is …?"}, "answer": "8.849 m"}]
    }
  ]
}
```

| Field | Required | Notes |
|---|---|---|
| `version` | yes | `1`. |
| `event_id` | no | Echo of the requested ID. |
| `title` | no | Kit/quiz title: string or `{"de", "en"}`. |
| `rounds[]` | yes | In the order played, including the estimate and ranking rounds. Up to 30 rounds are shown. Rounds without questions are skipped. |
| `rounds[].kind` | no | `general`, `picture`, `music`, `ranking`, `estimate` … (informational). |
| `rounds[].title` | no | String or `{"de", "en"}` (from `titlePair(round)`). |
| `rounds[].questions[]` | yes | Up to 60 per round. |
| `questions[].n` | no | Number shown; default = position. |
| `questions[].question` | yes* | String or `{"de", "en"}`. Music: `Titel N` / `Track N`. Picture rounds: the question text (or the round prompt), never the image. |
| `questions[].answer` | yes* | The correct answer as one string. Music: `artist — title` (or the artist only when only the artist scores, as in `buildDeck`). Ranking: the correct options in order, e.g. `"1. Nil, 2. Amazonas, 3. Jangtse"`. Estimate: the answer with unit. |
| `questions[].accepted` | no | Other accepted spellings (strings), shown as "Auch richtig". |
| `questions[].bonus` | no | Bonus points (> 0) for a bonus question. |

\* A question needs at least `question` or `answer`, otherwise it is skipped.
Texts are cut at 2,000 characters. LeagueLedger picks the `de`/`en` variant by
the player's UI language and falls back to the other one. Unknown fields are
ignored. The response may be at most 512 KB.

Recommended response headers: `Cache-Control: no-store`.

### Errors

| Status | Body | When |
|---|---|---|
| `401` | `{"error": "missing_signature" \| "invalid_timestamp" \| "stale_timestamp" \| "invalid_signature"}` | Signature check failed. |
| `404` | `{"error": "unknown_event" \| "not_delivered"}` | See lookup above. |
| `410` | `{"error": "expired"}` | Results delivered more than 15 days ago. |
| `503` | `{"error": "disabled"}` | Integration off in Quizarium (no `LEAGUELEDGER_URL`/secret). |

LeagueLedger treats every non-`200` answer, a timeout (5 seconds) and invalid
JSON the same way: the player sees "could not be loaded right now", and the
failure is cached for 30 seconds. Nothing is retried in the background.

### Quizarium checklist

* Route outside the kit cookie/session middleware, e.g. mounted at
  `/api/leagueledger/v1/night-answers/:eventId`, JSON only, small rate limit.
* Reuse `signature()` from `server/kits/leagueLedger.js` for the HMAC.
* Only reachable in-cluster if possible (LeagueLedger calls the service URL).
* Tests: valid signature → 200 with the mapped deck; wrong secret / stale
  timestamp → 401; unknown and undelivered `event_id` → 404; old delivery → 410;
  no images or streaming links in the body.
