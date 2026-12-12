# Quiz Nights & Schedule

!!! note
    LeagueLedger has no general-purpose "events" module. Its events are
    **quiz nights**: they are planned in a season plan, published to a calendar
    feed, booked through table reservations and filled with results.

## A quiz night's life

Every quiz night belongs to a league and a venue and has a date, a name and
optionally a start time, a public quizmaster name and a question set number.

| Status | Meaning | Counts in tables? |
|---|---|---|
| **Planned** | Announced in the season plan, no results yet | no |
| **Cancelled** | A planned night that will not take place | no |
| **Draft** | Results typed but not published; visible only to people who may edit them | no |
| **Published** | Results are public | **yes** |

A planned night is filled in place: player check-ins, the results form and the
results webhook all use the planned night of that league, venue and day instead
of creating a second one. Nights created as a *trial night* in the pub setup
wizard never appear publicly.

## Planning a season

Quizmasters, publicans and admins plan dates at **Quizmaster → Season plan**
(`/quizmaster/schedule`). One form creates a whole series:

| Field | Notes |
|---|---|
| League and venue | For a pub's own league the venue is always the pub's name. |
| Name | e.g. "Pub Quiz" |
| First date and start time | The first date must not be in the past. |
| Interval | Days between nights, default 14 (1–366). |
| Until / number of dates | One of the two; at most 60 dates per series and three years ahead. |
| Quizmaster | Optional public name for announcements. |

Days on which the venue already has a night (also a cancelled one) are skipped
and reported. Each
planned night can then be:

- **moved** to another day or time (only the time once players have checked
  in; not at all while tables are booked for it),
- **cancelled** (not once players have checked in or tables are booked; cancel
  the bookings first),
- **restored** after a cancellation, as long as the date is still ahead,
- given a **question set** number. If teams of the league already played that
  set, the plan warns which ones, and team pages list the sets a team knows.

**Rename venue** changes the venue name on every night of a league at once,
e.g. when a pub's name was typed in different ways.

A pub whose subscription has ended cannot plan new nights; existing ones stay
visible.

## Where planned nights appear

- the league page `/leagues/<slug>` (next five dates),
- the pub page `/pubs/<slug>` (*Next quiz*, with booking if enabled),
- the pub TV `/leagues/<slug>/tv` (next three dates),
- the public JSON (`next_nights`) and the
  [Public API v1](../integrations/public-api.md) (`/api/v1/leagues/<slug>/nights`),
- the calendar feed below.

## Calendar feed

Every active league has an iCalendar feed to subscribe to in Google Calendar,
Apple Calendar or Outlook:

```text
https://<your instance>/leagues/<slug>/calendar.ics
```

The pub page links it as **Dates in your calendar**. The feed contains

- every planned night up to two years ahead,
- cancelled nights, flagged as cancelled ("Cancelled: …"), so subscribed
  calendars drop them,
- nights of the last 60 days that have published results, linking to their
  night page.

Times are the pub's local time (Europe/Berlin); entries last three hours.
Nights without a time (e.g. opened by player check-ins, or planned for
midnight) are all-day entries. Drafts, players and quizmaster
accounts never appear. Calendar apps refresh the feed on their own schedule;
the server allows caching for five minutes.

## Table bookings

Each pub decides whether guests can reserve a table for a planned night:
no reservations, free reservations, or paid tickets via Stripe. Guests pick a
table on the pub page, get a confirmation mail with a link to manage or cancel
the booking, and bookings close when the quiz starts. Setup and payouts are
described in [Table booking](../integrations/table-booking.md).

## On the night and after

- **Check-in**: players scan the permanent check-in QR code on the table and
  choose the team they play for tonight. See
  [Seasons & Player Table](seasons-and-players.md).
- **Results**: the quizmaster enters and publishes them, see
  [Quizmaster Results](quizmaster.md). The planned night turns into a
  published one with its own page, see [Leaderboard](leaderboard.md).
- **Winner cards** for the top three and the estimate question, see
  [Points & Achievements](points-and-achievements.md#winner-cards).
- **Night mail and push**: players who opted in get a summary the morning
  after, see [Night Mail](../deployment/night-mail.md).
