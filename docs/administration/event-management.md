# Event Management (Quiz Nights)

!!! note "Events are quiz nights"
    LeagueLedger has no separate events module with its own admin forms. An
    *event* (`events` table) is one **quiz night** at one venue of one league.
    Nights are planned, filled with results, published and corrected from the
    quizmaster area (`/quizmaster/`), which admins, quizmasters and publicans
    share. The generic admin (`/admin/event`) is only needed for raw fixes and
    deletions.

## Lifecycle

| Status | Meaning | Counts in tables? | Public page? |
| --- | --- | --- | --- |
| `planned` | Announced in the season plan, no results yet. | No | Listed on the league page, the pub page, the embed and the calendar feed |
| `draft` | Results saved but not published. | No | Preview for people who may edit it |
| `published` | Results are official. | Yes | `/leaderboard/nights/<id>` |
| `cancelled` | A planned night that will not take place. | No | Managers only; the calendar feed marks it as cancelled |

Only published nights with results count: league table, player table, public
API, embed, TV page, share images and the mail after the quiz night all
ignore the other statuses.

## Where nights come from

- **Season plan** (`/quizmaster/schedule`): nights announced in advance.
- **Player check-in**: the first check-in of the evening opens the night if
  none is planned.
- **Results form** (`/quizmaster/results/new`): typing results for a day
  without a night creates it.
- **Result webhook** (`POST /api/v1/results`) from Quizarium; see
  [Quiz Results Webhook](../integrations/quiz-results-webhook.md).
- **QR admin link**: an admin can create a night while linking a QR set
  (see [QR Code Management](qr-code-management.md#linking-a-set-to-a-quiz-night)).
- **Setup wizard** (`/quizmaster/setup`): a *trial night* for a new pub, which
  always stays a draft and never awards anything.
- **Public API v1 and MCP server**: a key or connected app with the *Plan
  quiz nights* right can plan nights; see
  [Public API v1 & API Keys](../integrations/public-api.md).

Check-ins, the results form and the webhook all fill a planned night of the
same league, venue and day instead of creating a second one.

## Planning the season

`/quizmaster/schedule` is open to everyone who may enter results at the
venue: admins, quizmasters of the venue or the whole league, and publicans.

**Plan a series**: venue, name, first date, start time (default 19:00),
interval in days (default 14, at most 366), either an end date or a number
of nights (at most 60 per series; with both, the series stops at whichever
comes first) and optionally the quizmaster's name, which is shown publicly.
The first date must not be in the past, and nights may be planned up to three
years ahead. Days that already have a night at the venue are skipped. In a
league that belongs to a pub the venue is always the pub's name.

Per planned night:

| Action | Refused when |
| --- | --- |
| **Move** (day and/or time), also change the quizmaster's name and the question set | The new day is in the past or already has a night at the venue; players have checked in or tables are booked (then only the time may change, not the day). Printed winner cards follow the new date. |
| **Cancel** | Players have checked in, or tables are booked (cancel the bookings first). |
| **Restore** a cancelled night | The night is in the past, or the day has another night by now. |

**Rename venue** changes the venue name on every night of a league (for
example "The Red Lion, High Street 8" → "Red Lion"). Only admins and
league-wide quizmasters may do this; it is refused if a day would end up with
two nights under the new name.

Each planned night has **Enter results** (opens the results form for that
day and venue) and **Print winner cards**. If a night's question set was
already played by teams of the league, the plan lists them as a warning.

Planned nights appear in the league's calendar feed
(`/leagues/<slug>/calendar.ics`).

## Entering and publishing results

The results form is described in [Quizmaster Guide](../user-guide/quizmaster.md):
one row per team, optional points per round, the estimate deviation as
tiebreaker, and a score sheet photo that can prefill the form.

- **Save as draft** keeps the night invisible to the public.
- **Publish results** makes it count. Saving a published night as a draft
  takes it out of the tables again.

Publishing also queues the pub's [outbound webhooks](../integrations/outbound-webhooks.md),
and the next run of the [night mail](../deployment/night-mail.md) mails the
players who opted in.

## Corrections

**Edit** on the quizmaster page (`/quizmaster/events/<id>/edit`) is allowed for:

- admins;
- the venue's publicans (every night of their venue or pub);
- the quizmaster who entered the night;
- quizmasters with the **may correct every night** switch for their venue
  (granted by an admin or the publican on `/quizmaster/venue`).

Nights delivered by the result webhook are not edited here; a new delivery
from the sending system replaces them. Every save is logged with user and
time under **Changes** at the bottom of the edit page (created, draft,
updated, published, unpublished).

## Paused leagues

When a pub's subscription has ended (or an admin set the pub to *Paused*,
see [Pubs & Pub Groups](pubs.md#kaufdeinquiz-subscription)), its league is
paused: existing nights stay visible, but no new nights can be planned,
entered, opened by check-ins or started as a trial night, and the score sheet
photo is switched off.

## Raw edits and deletion (admins)

`/admin/event/<id>` shows every column of a night (name, venue in `location`,
date, status, source, quiz set, quizmaster). Prefer the quizmaster pages,
which validate input and keep the change log; use the generic form only for
fields those pages do not offer.

Deleting a night in `/admin/event` removes its results, player list,
check-ins and mail log, and unlinks QR codes and achievements from it. Its
change log and its free table reservations are removed by the database with
it. The delete is logged in the audit log.

A night with **table bookings that involve a payment** (paid, payment in
progress, refund due or refunded) cannot be deleted: the request is refused
with an error, because those bookings are the record for the refund and the
pub's payout. Cancel such a night in the season plan instead; its paid tables
are then listed for a refund. A night that should simply not happen is better
**cancelled** there in any case.

## Related pages

- [Quizmaster Guide](../user-guide/quizmaster.md)
- [Seasons & Player Table](../user-guide/seasons-and-players.md)
- [Events](../user-guide/events.md)
- [Roles and Permissions](roles-and-permissions.md)
- [League Management](league-management.md)
