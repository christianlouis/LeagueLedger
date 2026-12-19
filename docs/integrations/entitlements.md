# Pub subscription entitlements (KaufDeinQuiz → LeagueLedger)

A KaufDeinQuiz Pub-Abo includes LeagueLedger. When the shop approves a pub's
subscription, it tells LeagueLedger with a signed webhook. LeagueLedger then
creates the pub and its house league, or updates them. When the subscription
ends, the pub is **paused** (frozen). Issue #221, shop side quizarium #132/#256.

## Endpoint

`POST /api/v1/entitlements`, JSON body, signed like the
[results webhook](quiz-results-webhook.md):

- `X-LeagueLedger-Timestamp`: Unix seconds (±5 minutes)
- `X-LeagueLedger-Signature`: `sha256=` + hex HMAC-SHA256 of `"<timestamp>.<raw body>"`

Secret: `LEAGUELEDGER_ENTITLEMENTS_SECRET` (comma-separated for rotation).
If it is unset, the results secret `LEAGUELEDGER_RESULTS_WEBHOOK_SECRET` is
used. Without any secret the endpoint answers `503 webhook_disabled`.

```json
{
  "event_id": "quizarium-ent-…",
  "source": "quizarium",
  "subscription_ref": "kdq-0123456789abcdef01234567",
  "plan": "subscription",
  "status": "active",
  "pub": {"name": "The Crown", "city": "Lüneburg", "website": "https://crown.example"},
  "issued_at": "2026-12-11T10:00:00+01:00"
}
```

| Field | Required | Notes |
| --- | --- | --- |
| `event_id` | yes | Unique id of this message (1–120 characters). Sending the same id again for the same subscription answers `duplicate`. |
| `source` | no | Sender name, default `quizarium` (`[a-z0-9_.-]`, max 30). |
| `subscription_ref` | yes | Opaque, stable id per shop customer, 8–64 characters of `A-Z a-z 0-9 _ . : -`, no personal data. |
| `plan` | no | Only `subscription`. |
| `status` | yes | `active` or `frozen`. |
| `pub.name` | yes | 2–200 characters. Used only when the pub is created. |
| `pub.city`, `pub.website` | no | Max 100 / 255 characters; `website` must start with `http://` or `https://`, otherwise it is ignored. |
| `issued_at` | yes | ISO 8601 time the shop issued the state. Older messages than the last applied one are ignored (`stale`). |
| `contact_email` | no | The subscriber. On `created`/`updated` of an active pub that has no publican and no open publican invitation, LeagueLedger invites this address once as the pub's publican (mail sent by the first admin account). Max 254 characters. |
| `language` | no | `de` or `en`: language of that invitation mail (default `de`). |

The body may be at most 16 KiB (`413 payload_too_large`).

Example:

```bash
BASE=https://leagueledger.example.org
TS=$(date +%s)
SIG="sha256=$( { printf '%s.' "$TS"; cat entitlement.json; } | openssl dgst -sha256 -hmac "$SECRET" | sed 's/^.*= //')"
curl -sS -X POST "$BASE/api/v1/entitlements" -H 'Content-Type: application/json' \
  -H "X-LeagueLedger-Timestamp: $TS" -H "X-LeagueLedger-Signature: $SIG" --data-binary @entitlement.json
```

## Behaviour

| Case | Answer |
| --- | --- |
| Unknown ref, pub name free | `201 created`: pub + house league "<Pub> Quiz-Liga" (slug/name get `-2`, ` 2` … on a clash) with the KDQ house points 25/20/15/10/5 for places 1–5 |
| Known ref | `200 updated`: status, city and website updated; name and slug stay (the name is the venue of existing nights) |
| Unknown ref with `status: frozen` | `200 stale`, nothing is created (`pub`/`league` are `null`) |
| Same `event_id` again | `200 duplicate` |
| `issued_at` older than the last applied one | `200 stale`, nothing changes |
| Unknown ref, name taken by another pub | `409 {"status":"conflict","reason":"pub_name_taken"}` |
| Bad signature / payload | `401` / `422` (same error codes as the [results webhook](quiz-results-webhook.md#errors)) |
| No secret configured | `503 webhook_disabled` |

Success body:

```json
{"status": "created", "plan_status": "active", "pub": {"slug": "the-crown"}, "league": {"slug": "the-crown"}}
```

`pub` and `league` are `null` when nothing was created. A known ref without a
house league gets one when an `active` entitlement arrives.

Nothing is ever deleted. A **frozen** pub keeps its pub page, league, tables
and past nights. What is blocked while frozen:

- results webhook: a delivery that would create a new night → `403 {"status":"frozen"}`
  (corrections of existing nights still work)
- quizmaster results form for a new night, the season plan, check-ins that
  would open a new night, and creating nights from the QR admin page

Quizmasters and publicans see a notice on `/quizmaster/`.

## Resolving a name conflict

LeagueLedger logs the conflict with the pub id and the subscription ref.
An admin opens `/admin/pubs/<id>`, enters the ref in **KaufDeinQuiz
subscription** and saves. The next entitlement the shop sends for that ref
then updates the linked pub. Clearing the field removes the link and any pause.
