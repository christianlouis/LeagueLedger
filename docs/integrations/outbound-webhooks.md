# Outbound webhooks per pub

LeagueLedger can tell other systems when a quiz night at a pub has results:
Zapier, Make, n8n, the pub's own website, a Discord bot and so on. Every pub
enters its own receivers; nobody else gets the pub's data.

## Set up

1. Log in as an admin or a publican of the pub.
2. Open **Quizmaster → Pub showcase → Webhooks** (`/quizmaster/pubs/<id>/webhooks`).
3. Enter the receiver address (`https://...`), e.g. a Zapier "Catch Hook" URL.
4. Copy the **signing secret** shown below the receiver into the receiving system.
5. Click **Send test message**. The list of deliveries shows the answer.

Up to 3 receivers per pub. A receiver can be paused, deleted, or get a new
secret (the old one stops working immediately).

Allowed are `https` addresses whose host name resolves to public IP addresses
only. Addresses in private networks (`10.x`, `192.168.x`, `localhost`, cluster
services, ...) are refused, also when DNS changes later: LeagueLedger checks
the address again before every delivery and connects to the checked IP.
Redirects are not followed.

## When a message is sent

| Event (`type`) | When |
| --- | --- |
| `night.published` | A night at the pub is published for the first time (result form, score-sheet photo, results webhook). |
| `night.updated` | A published night is saved again (corrected results, other date, ...). |
| `night.unpublished` | A published night is set back to draft. `results` is empty. |
| `ping` | The **Send test message** button. |

A night belongs to the pub whose name matches the night's venue, otherwise to
the pub of the night's league. Drafts, planned nights and trial nights of the
setup wizard never send anything.

## Request

```
POST <your URL>
Content-Type: application/json; charset=utf-8
User-Agent: LeagueLedger-Webhooks/1
X-LeagueLedger-Event: night.published
X-LeagueLedger-Delivery: 5b0c6a8e-...-uuid
X-LeagueLedger-Timestamp: 1765497600
X-LeagueLedger-Signature: sha256=<hex HMAC>
```

```json
{
  "id": "5b0c6a8e-1f0e-4f43-9a55-0e8a3c1e9f10",
  "type": "night.published",
  "created_at": "2026-12-12T21:45:03Z",
  "pub": {"name": "Irish Rover", "slug": "irish-rover", "url": "https://app.leagueledger.net/pubs/irish-rover"},
  "league": {"name": "Rover Liga 2027", "slug": "rover-2027", "url": "https://app.leagueledger.net/leagues/rover-2027"},
  "night": {
    "id": 412,
    "name": "Quiz Night",
    "date": "2026-12-17T19:00:00",
    "timezone": "Europe/Berlin",
    "venue": "Irish Rover",
    "quiz_set": "2026-50",
    "quizmaster": "Alex",
    "url": "https://app.leagueledger.net/leaderboard/nights/412",
    "teams": 2
  },
  "results": [
    {"place": 1, "team": "Quizzly Bears", "quiz_points": 61, "league_points": 10},
    {"place": 2, "team": "Trivia Newton John", "quiz_points": 58.5, "league_points": 8}
  ]
}
```

`date` is the local wall-clock time of the night as stored, without offset;
`timezone` is currently always `Europe/Berlin`. `league` can be `null`;
`quiz_set` and `quizmaster` can be `null`. Only data that the public night
page shows is sent: team names, places and points. No player names, no e-mail
addresses. The JSON body is compact with sorted keys; always verify the
signature over the raw bytes.

The test message (`ping`) has no `league`, `night` or `results`:

```json
{
  "id": "0d6f…",
  "type": "ping",
  "created_at": "2026-12-12T21:40:00Z",
  "pub": {"name": "Irish Rover", "slug": "irish-rover", "url": "https://app.leagueledger.net/pubs/irish-rover"},
  "message": "Test message from LeagueLedger. Your receiver works."
}
```

## Answer and retries

Answer with any `2xx` status within 10 seconds. The response body is ignored;
the delivery list shows the status code or the error. Everything else (other
status, timeout, network error) is retried after 1 min, 5 min, 30 min, 2 h,
6 h and 24 h; after 7 attempts the delivery is marked as failed and can be
sent again by hand from the webhooks page.

Delivery is **at least once**: the same message may arrive twice (same
`X-LeagueLedger-Delivery` / `id`). Store the `id` and ignore repeats. Several
messages for one night can arrive; the newest `created_at` wins.

## Verify the signature

Same scheme as the [inbound results webhook](quiz-results-webhook.md):
HMAC-SHA256 with the receiver's secret over `<timestamp>.<raw body>`, hex,
prefixed with `sha256=`. Use the raw request body, not re-serialized JSON, and
reject timestamps older than 5 minutes.

Python:

```python
import hashlib, hmac, time

def valid(secret: str, timestamp: str, signature: str, body: bytes) -> bool:
    if abs(time.time() - int(timestamp)) > 300:
        return False
    expected = "sha256=" + hmac.new(secret.encode(), timestamp.encode() + b"." + body,
                                    hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)
```

Node.js:

```js
const crypto = require("crypto");
function valid(secret, timestamp, signature, rawBody) {
  if (Math.abs(Date.now() / 1000 - Number(timestamp)) > 300) return false;
  const expected = "sha256=" + crypto.createHmac("sha256", secret)
    .update(`${timestamp}.${rawBody}`).digest("hex");
  return expected.length === signature.length &&
    crypto.timingSafeEqual(Buffer.from(expected), Buffer.from(signature));
}
```

Zapier and Make can't check signatures in the free "catch hook" step; there the
secret URL itself is the protection. Don't share it.

## Operation

The web app sends due deliveries every 30 seconds in the background (up to
50 per round); several replicas are safe (a sender leases a delivery for two
minutes before sending). Delivered and failed deliveries are deleted after 30
days. For a manual run, e.g. to drain the queue while debugging:
`python -m app.outbound_webhooks [--prune]` (prints a JSON summary).

Messages are only queued for receivers that are active when the night is
saved; a receiver added later does not get older nights. Pausing a receiver
stops new messages for it, and deliveries still queued for it are marked as
failed at their next attempt (send them again by hand after resuming).

To try a receiver by hand, a signed request looks like this:

```bash
BODY='{"id":"test-1","type":"ping"}'
TS=$(date +%s)
SIG="sha256=$(printf '%s.%s' "$TS" "$BODY" | openssl dgst -sha256 -hmac "$WEBHOOK_SECRET" | sed 's/^.*= //')"
curl -sS -X POST "https://receiver.example.org/hook" -H 'Content-Type: application/json; charset=utf-8' \
  -H "X-LeagueLedger-Event: ping" -H "X-LeagueLedger-Delivery: test-1" \
  -H "X-LeagueLedger-Timestamp: $TS" -H "X-LeagueLedger-Signature: $SIG" --data "$BODY"
```
