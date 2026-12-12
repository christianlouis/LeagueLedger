# Quiz Nights & Schedule

LeagueLedger has no general-purpose "events" module. Its events are **quiz
nights**: the quizmaster plans them in a season plan, players find them on the
league and pub pages and in a calendar feed, guests can book a table, and after
the night the results go in.

## A quiz night's life

Every quiz night belongs to a league and a venue and has a date, a name and
optionally a start time, the quizmaster's name and a question set number.

| Status | Meaning | Counts in tables? |
| --- | --- | --- |
| **Planned** | Announced in the season plan, no results yet | no |
| **Cancelled** | A planned night that will not take place | no |
| **Draft** | Results typed but not published; visible only to the people who may edit them | no |
| **Published** | Results are public | **yes** |

Quizmasters, publicans and admins plan the dates at **Quizmaster → Season
plan**; how that works is described in
[Event Management](../administration/event-management.md#planning-the-season).
Planned nights can be moved or cancelled until players have checked in or
tables are booked.

## Where to find the next quiz nights

- the **league page** `/leagues/<slug>`: the next five dates,
- the **pub page** `/pubs/<slug>`: *Next quiz* with date, time, quizmaster,
  question set and the booking button, plus *Further dates*,
- the **pub TV** `/leagues/<slug>/tv`: the next three dates,
- the **calendar feed** (below),
- the team pass in your phone's wallet, if you added one
  ([App, Notifications & Wallet](phone-app.md#team-pass-in-your-wallet)).

The pub page also has a *Tell your team* link that shares the next date via
WhatsApp.

## Calendar feed

Every active league has a calendar feed you can subscribe to in Google
Calendar, Apple Calendar or Outlook. The pub page links it as **Dates in your
calendar**; the address is

```text
https://<your LeagueLedger site>/leagues/<slug>/calendar.ics
```

To subscribe, copy that link and add it in your calendar app as a calendar
"from URL" or "subscription" (opening the link on a phone usually offers this
directly). A subscription stays up to date on its own; importing the file once
does not.

The feed contains

- every planned night up to two years ahead,
- cancelled nights, flagged "Cancelled: …", so subscribed calendars show the
  change,
- nights of the last 60 days, with a link to the night page once results are
  published.

Times are the pub's local time (Europe/Berlin); entries last three hours.
Nights without a start time are all-day entries. Players' names never appear
in the feed. Calendar apps refresh subscriptions on their own schedule, from
every few minutes to once a day.

## Booking a table

Each pub decides whether guests can reserve a table: no reservations ("No
reservations: first come, first served."), free reservations, or tables paid
online. You need **no account** to book.

1. On the pub page press **Book a table** (or **Buy a table** for paid
   tables) under *Next quiz*. Bookings are for the next planned night.
2. **Pick your table**; booked tables are marked *booked*. A seat plan picture
   may show where the tables are.
3. Enter the **Team name**, **How many of you?**, **Your name** and
   **E-mail**, agree to the privacy note and press **Reserve table** (or
   **Continue to payment**).
4. Free reservations are confirmed at once: "Table reserved!". Paid tables
   are yours once the payment is through; you get an e-mail either way.

The confirmation e-mail contains a link to your booking. There you see the
table, team and price and can **Cancel reservation** until the quiz starts.
Paid tables cannot be cancelled online; talk to the pub. Bookings close when
the quiz starts. Your name and e-mail address are deleted 28 days after the
quiz. How pubs set this up: [Table booking](../integrations/table-booking.md).

## On the night and after

- **Check-in**: scan the check-in code on the table and choose the team you
  play for tonight; see [QR Codes](qr-codes.md#checking-in-at-the-table).
- **Results**: the quizmaster enters and publishes them; the night then gets
  its own page, see [Leaderboard](leaderboard.md#quiz-night-page).
- **Winner cards** for the top three and the estimate question; see
  [QR Codes](qr-codes.md#winner-cards).
- **Mail and push**: players who opted in get a summary the morning after and
  a push when the results are out; see
  [App, Notifications & Wallet](phone-app.md).
