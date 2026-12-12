# Integrations Overview

This page lists every way other systems can talk to LeagueLedger, or
LeagueLedger to them. In the examples, `https://app.leagueledger.net` is the
hosted instance; on your own installation use your `LEAGUELEDGER_BASE_URL`.

## Interfaces at a glance

| Interface | Direction | Endpoint | Authentication | Details |
| --- | --- | --- | --- | --- |
| Public API v1 | in (read/write) | `/api/v1/…` | none for reads; `Authorization: Bearer ll_…` API key for writes | [Public API v1](public-api.md) |
| Public JSON (legacy) | in (read) | `/api/public/leagues…` | none | [Embed, JSON & WordPress](embed-and-wordpress.md) |
| Embed widgets | in (read) | `/embed/leagues/<slug>`, `/embed/pubs/<slug>` | none | [Embed, JSON & WordPress](embed-and-wordpress.md) |
| Calendar feed | in (read) | `/leagues/<slug>/calendar.ics` | none | [Optional Features](../deployment/optional-features.md#calendar-feed) |
| MCP server | in (read/write) | `/mcp`, OAuth under `/oauth` | OAuth 2.1 bearer token or API key | [MCP Server](mcp.md) |
| Quiz results webhook | in (write) | `POST /api/v1/results` | HMAC signature | [Quiz Results Webhook](quiz-results-webhook.md) |
| Subscription entitlements | in (write) | `POST /api/v1/entitlements` | HMAC signature | [Entitlements](entitlements.md) |
| Stripe webhook | in | `POST /api/stripe/webhook` | Stripe signature | [Table Booking](table-booking.md) |
| PassKit web service | in | `/wallet/apple/v1/…` | `Authorization: ApplePass <token>` | [Wallet Passes](wallet-passes.md) |
| Health probes | in | `/livez`, `/healthz` | none | [Production Setup](../deployment/production.md#health-checks) |
| Outbound webhooks per pub | out | the pub's receiver URLs | HMAC signature | [Outbound Webhooks](outbound-webhooks.md) |
| Night answers | out | `GET <NIGHT_ANSWERS_URL>/<event_id>` | HMAC signature | [Night Answers](night-answers.md) |
| Login providers | out | Apple, Google, OIDC, … | OAuth 2.0 / OIDC | [Social Login](social-login.md) |
| E-mail | out | SMTP | SMTP login | [Email Service](email-service.md) |

The OpenAPI description of the app is at `/openapi.json`. It also lists many
HTML routes; treat only `/api/v1` and the documented webhooks as stable
contracts.

## The shared HMAC signature

The results webhook, the entitlements webhook, the outbound webhooks and the
night-answers request all use the same scheme:

```
X-LeagueLedger-Timestamp: <unix seconds>
X-LeagueLedger-Signature: sha256=<hex HMAC-SHA256(secret, "<timestamp>.<message>")>
```

* `<message>` is the raw request body. For the night-answers `GET` (no body)
  it is `night-answers:<event_id>`.
* Timestamps more than 300 seconds off are rejected (replay protection);
  keep the sender's clock in sync.
* Compare in constant time. Inbound secrets can be lists
  (`new-secret,old-secret`) for rotation without downtime.
* Sign and send the exact same bytes; do not re-serialise the JSON.

Signing in the shell (the same for every inbound webhook):

```bash
TS=$(date +%s)
SIG="sha256=$( { printf '%s.' "$TS"; cat body.json; } | openssl dgst -sha256 -hmac "$SECRET" | sed 's/^.*= //')"
curl -sS -X POST "https://app.leagueledger.net/api/v1/results" \
  -H 'Content-Type: application/json' \
  -H "X-LeagueLedger-Timestamp: $TS" -H "X-LeagueLedger-Signature: $SIG" \
  --data-binary @body.json
```

Verifying in Python (e.g. in an outbound webhook receiver):

```python
import hashlib, hmac, time

def valid(secret: str, timestamp: str, signature: str, body: bytes) -> bool:
    if abs(time.time() - int(timestamp)) > 300:
        return False
    expected = "sha256=" + hmac.new(secret.encode(), timestamp.encode() + b"." + body,
                                    hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)
```

## Error format

The JSON interfaces answer errors as JSON with a machine-readable code:

* Public API v1: `{"error": "<code>"}` (plus `night` on `409 night_exists`).
* Inbound webhooks: `{"status": "error", "error": "<code>", "detail": ...}`.
* FastAPI validation errors on `/api/v1` query parameters: `422` with
  FastAPI's `{"detail": [...]}`.

## The `integrations/` folder

The repository's `integrations/` folder holds code that runs **outside**
LeagueLedger:

| Path | What it is |
| --- | --- |
| `integrations/wordpress/leagueledger/` | WordPress plugin (`leagueledger.php`, `readme.txt`) with the `[leagueledger]` shortcode for league tables and the pub showcase. The app serves it as a zip at `/integrations/wordpress/leagueledger.zip`. See [Embed, JSON & WordPress](embed-and-wordpress.md#3-wordpress-plugin). |
| `integrations/cloudflare/custom-domain-worker.js` | Cloudflare Worker that forwards a pub's own domain to the app with `X-LL-Pub-Host` and `X-LL-Proxy-Secret`. See [Pub Showcase](pub-showcase.md#own-domain). |
