# Table booking and tickets

Each pub chooses one of three levels on `/quizmaster/pubs/<id>/bookings`
(publicans and admins; quizmasters see the bookings only):

| Mode | Guests see | Money |
|------|-----------|-------|
| `none` (default) | "No reservations: first come, first served" plus the pub's note | - |
| `reserve` | seat plan, pick a free table, confirmation mail with cancel link | free |
| `tickets` | seat plan, pick a table, pay it in Stripe Checkout | the instance operator's Stripe account collects and pays the pub's share out (on app.leagueledger.net: KaufDeinQuiz) |

A booking is always for a **whole table** (`pub_tables`: label + seats). The
unique `table_bookings.slot` ("event:table") makes double bookings impossible.
Bookings close when the quiz starts. Booking forms run on the main address
(the pub's own domain links there because the CSRF token lives in the session).

### Seat plan picture

Optionally, the pub uploads a photo or drawing of the room with the tables
marked (using the names from the list). It is shown above the table choice for
orientation only; the bookable tables still come from the list. Stored in the
database (`pubs.seat_plan_image`, JPEG or PNG, shrunk to 1600 px, EXIF removed)
and served at `/pubs/<slug>/seat-plan`.

## Tickets (Stripe)

The `tickets` mode needs a Stripe account. Set in the deployment (as secrets,
not in the repository):

* `STRIPE_SECRET_KEY` (required): a secret or restricted key with read and
  write access to Checkout Sessions. Payments land in that Stripe account;
  the operator of the instance pays the pubs their share (see below).
* `STRIPE_WEBHOOK_SECRET` (optional): the signing secret (`whsec_…`) of a
  webhook endpoint `https://<your domain>/api/stripe/webhook` with the events
  `checkout.session.completed`, `checkout.session.expired`,
  `checkout.session.async_payment_succeeded` and
  `checkout.session.async_payment_failed`. Without the secret the endpoint
  answers `400` to everything.

No webhook is needed: LeagueLedger looks the Checkout session up itself when the
guest comes back from Stripe (`?paid=1`) and every 5 minutes in the background
(pending bookings, plus holds that ran out in the last two hours, so a late
payment is still recorded or flagged for a refund). The webhook only makes it
instant. Without `STRIPE_SECRET_KEY` the tickets mode cannot be chosen and pubs
set to it show "no reservations". A pub also needs a table price greater
than zero.

* Prices are in **EUR** only, at most 1,000 EUR per table.
* Checkout sessions run 30 minutes; the table is held 35 minutes (`pending`)
  and released afterwards.
* Invoices/receipts come from Stripe (`invoice_creation` is on); tax settings
  live in the Stripe account.
* Webhook signatures are checked like Stripe's own libraries do (`t=…,v1=…`,
  HMAC-SHA256, 5 minutes tolerance).

To test locally, forward Stripe's events with the Stripe CLI:
`stripe listen --forward-to localhost:8000/api/stripe/webhook` and use the
`whsec_…` it prints as `STRIPE_WEBHOOK_SECRET`.

## Revenue share and payout

`pubs.pub_share_percent` (admins only) is applied when the booking is made and
stored per booking (`pub_share_cents`), so later changes don't touch old
bookings. The bookings page lists sold tables with the pub's share (totals are
SQL sums over all bookings); admins mark each one "paid out" after the transfer.

Paid tables can only be cancelled by an admin, and not after the share was paid
out; they become `refund_due`. A payment that arrives after its table was given
away is `conflict`; a payment for a booking that was cancelled meanwhile becomes
`refund_due`. Both show as "refund needed" until an admin refunds in the Stripe
dashboard and clicks "Mark as refunded".

Webhook deliveries are idempotent: the status changes with a conditional UPDATE
(only `pending`/`expired` can become `paid`), so replays send no second mail. If
the session id was not saved, the webhook matches `client_reference_id` when
amount and currency fit. Leaving Stripe via "back" expires the Checkout session
before the table is freed.

Nights with booked tables cannot be cancelled or moved to another day in the
season plan; cancel the bookings first.

## Privacy

Contact name and e-mail are deleted 28 days after the night (`purge_contacts`,
run every 5 minutes by a background task and on page views); amount, team name and table
stay for the payout. One table per e-mail address and night, and at most 8
booking attempts per visitor in 10 minutes.
