# Table booking and tickets

Each pub chooses one of three levels on `/quizmaster/pubs/<id>/bookings`
(publicans and admins; quizmasters see the bookings only):

| Mode | Guests see | Money |
|------|-----------|-------|
| `none` (default) | "No reservations: first come, first served" plus the pub's note | - |
| `reserve` | seat plan, pick a free table, confirmation mail with cancel link | free |
| `tickets` | seat plan, pick a table, pay it in Stripe Checkout | KaufDeinQuiz collects, pays the pub's share out |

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

Set in the deployment (secrets in 1Password, not in the repo):

* `STRIPE_SECRET_KEY` (required) - key with read/write access to Checkout
  Sessions. Prod reuses the KaufDeinQuiz Stripe key: the k8s ExternalSecret
  copies it from the kits Secret, so payments land in the same Stripe account.
* `STRIPE_WEBHOOK_SECRET` (optional) - signing secret of a webhook endpoint
  `https://app.leagueledger.net/api/stripe/webhook` with the events
  `checkout.session.completed`, `checkout.session.expired`,
  `checkout.session.async_payment_succeeded`, `checkout.session.async_payment_failed`.

No webhook is needed: LeagueLedger looks the Checkout session up itself when the
guest comes back from Stripe (`?paid=1`) and every 5 minutes in the background
(pending bookings, plus holds that ran out in the last two hours, so a late
payment is still recorded or flagged for a refund). The webhook only makes it
instant. Without `STRIPE_SECRET_KEY` the tickets mode cannot be chosen and pubs
set to it show "no reservations". Checkout sessions run 30 minutes; the table is
held 35 minutes (`pending`) and released afterwards.
Invoices/receipts come from Stripe (`invoice_creation` is on); tax settings live
in the Stripe account.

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
stay for the payout. One table per e-mail address and night.
