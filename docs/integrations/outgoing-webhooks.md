# Outgoing results webhook

When a quiz night at a pub is **published**, LeagueLedger can send its results
as signed JSON to a system of the pub: its website, a screen in the bar, a chat
bot, a spreadsheet automation (#231). It is the outgoing counterpart of the
[inbound results webhook](quiz-results-webhook.md) and uses the same
signature scheme.

## Setting it up

**Quizmaster → Pub showcase & social media → Results webhook**
(`/quizmaster/pubs/{id}/webhook`). Publicans of the pub, its quizmasters and
admins can:

* enter the receiver address (one per pub, `https://` only),
* see the **signing secret once** when the receiver is first saved, and create
  a new one at any time (the old one stops working at once),
* **send a test event** (`ping`) and see the HTTP status right away,
* pause, resume or remove the receiver,
* read the delivery log (last 30 deliveries: event, status, attempts, last
  HTTP status or error, next try).

The secret is never stored: LeagueLedger derives it from its `SECRET_KEY` and
a random value kept with the receiver. A copy of the database alone therefore
cannot forge deliveries. Changing the app's `SECRET_KEY` changes every
webhook secret; create new ones afterwards.

## Which nights are sent

A night belongs to the pub whose name is the night's venue. A delivery is
queued when such a night is saved as **published** with results:

* `quiz_night.published`: the night was new, planned or a draft before,
* `quiz_night.updated`: a published night was corrected (or delivered again
  by the inbound webhook with changed results).

Drafts, planned and cancelled nights, setup-wizard trial nights and pub-group
leagues are never sent. Both ways of publishing count: the quizmaster form
and the inbound results webhook.

## Request

```
POST <your URL>
Content-Type: application/json
User-Agent: LeagueLedger-Webhook/1
X-LeagueLedger-Event: quiz_night.published
X-LeagueLedger-Delivery: 6f1d0c0e-5d0a-4a3e-9d8e-2f3c1b7a9e10
X-LeagueLedger-Timestamp: 1767000000
X-LeagueLedger-Signature: sha256=<hex>
```

```json
{
  "id": "6f1d0c0e-5d0a-4a3e-9d8e-2f3c1b7a9e10",
  "type": "quiz_night.published",
  "created_at": "2026-11-27T21:45:00Z",
  "pub": {"name": "Irish Rover", "slug": "irish-rover"},
  "data": {
    "night": {
      "id": 42, "name": "Pub Quiz", "status": "published",
      "date": "2026-11-27", "time": "20:00", "venue": "Irish Rover",
      "league": {"slug": "irish-rover", "name": "Rover League"},
      "quiz_set": "117",
      "url": "https://rover.leagueledger.net/leaderboard/nights/42",
      "results": [
        {"placement": 1, "team": {"id": 7, "name": "Quizzly Bears"},
         "quiz_points": 48.5, "league_points": 10, "rounds": [], "tiebreak": null},
        {"placement": 2, "team": {"id": 9, "name": "Trivia Newton John"},
         "quiz_points": 45, "league_points": 8, "rounds": [], "tiebreak": null}
      ]
    }
  }
}
```

`data.night` has the same fields as `GET /api/v1/nights/{id}` of the
[public API](public-api.md), with the league as an object. Only public fields
are sent: no e-mail addresses, no accounts, no player names, no quizmaster.
A `ping` carries `{"message": "..."}` as `data`.

`id` is the delivery id: retries of one delivery send the same body and the
same id, so use it to ignore duplicates.

## Verifying the signature

```
signed_payload = <X-LeagueLedger-Timestamp> + "." + <raw request body bytes>
signature      = "sha256=" + hex(HMAC_SHA256(secret, signed_payload))
```

Compare in constant time and reject timestamps older than a few minutes.

```python
import hashlib, hmac, time

def verify(secret: str, timestamp: str, signature: str, body: bytes) -> bool:
    if abs(time.time() - int(timestamp)) > 300:
        return False
    expected = "sha256=" + hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)
```

```js
const expected = 'sha256=' + crypto.createHmac('sha256', secret).update(`${ts}.${rawBody}`).digest('hex');
const ok = crypto.timingSafeEqual(Buffer.from(expected), Buffer.from(signatureHeader));
```

## Delivery and retries

* The delivery is written in the same database transaction as the published
  night (outbox), and sent right after the commit.
* Any `2xx` answer counts as delivered. Anything else (other status codes,
  timeouts after 10 s, TLS or connection errors) is retried after 1 min,
  5 min, 15 min, 1 h, 3 h, 6 h, 12 h and 24 h; after the 9th failed attempt
  the delivery is marked failed. Test pings are not retried.
* Redirects are not followed; the response body is ignored.
* Retries are sent by `python -m app.outgoing_webhooks`, run every few
  minutes as a Kubernetes CronJob (see below). Several runs or replicas at the
  same time never send one delivery twice concurrently: each delivery is
  claimed with a conditional database update first.
* Delivered and failed entries older than 90 days are removed by the same job.

## Security (SSRF)

* Only `https://` addresses; no user name or password in the URL.
* Refused when saving: `localhost`, single-label host names, internal
  suffixes (`.local`, `.internal`, `.svc`, `.cluster.local`, `.lan`, …) and IP
  addresses outside the public internet.
* At every send the host name is resolved and **every** address must be
  public: no private (10/8, 172.16/12, 192.168/16, fc00::/7), loopback,
  link-local (169.254/16 incl. cloud metadata, fe80::/10), shared/CGNAT
  (100.64/10, often used for cluster networks), multicast, reserved or
  unspecified addresses. The connection then goes to the checked address
  while TLS verifies the certificate for the host name, so DNS rebinding
  cannot redirect it. No proxy from the environment is used.

## Operations

CronJob command (same image and environment as the app):

```
python -m app.outgoing_webhooks            # sends every due delivery, prunes the log
python -m app.outgoing_webhooks --limit 500
```

Suggested schedule: `*/5 * * * *` with `concurrencyPolicy: Forbid`. The
command exits 0 when the run itself worked; individual failed deliveries are
recorded in the log, not in the exit code. Without the CronJob, the first
attempt right after publishing still happens; only retries wait for it.
