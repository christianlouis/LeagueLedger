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

`subscription_ref` is an opaque, stable id per shop customer (8–64 characters,
no personal data). `status` is `active` or `frozen`.

## Behaviour

| Case | Answer |
| --- | --- |
| Unknown ref, pub name free | `201 created`: pub + house league "<Pub> Quiz-Liga" (slug/name get `-2`, ` 2` … on a clash) |
| Known ref | `200 updated`: status, city and website updated; name and slug stay (the name is the venue of existing nights) |
| Unknown ref with `status: frozen` | `200 stale`, nothing is created (`pub`/`league` are `null`) |
| Same `event_id` again | `200 duplicate` |
| `issued_at` older than the last applied one | `200 stale`, nothing changes |
| Unknown ref, name taken by another pub | `409 {"status":"conflict","reason":"pub_name_taken"}` |
| Bad signature / payload | `401` / `422` |

Success body: `{"status", "plan_status", "pub": {"slug"}, "league": {"slug"} | null}`.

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
subscription** and saves. The shop offers the entitlement again within a day;
it then updates the linked pub. Clearing the field removes the link and any pause.
