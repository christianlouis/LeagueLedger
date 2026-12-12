# Publican Guide

A **publican** owns a venue: the pub where the quiz takes place. Publicans can
do everything a quizmaster does (see the [Quizmaster Guide](quizmaster.md))
for every night at their venue, and they also run the venue: its
quizmasters, its look, its public page and table booking.

## Two kinds of publican

| Kind | Granted by | Covers |
| --- | --- | --- |
| **Pub publican** | An admin on the pub's admin page (`/admin/pubs/<id>`), or an invitation from there or from the setup wizard. | One pub, in every league the pub runs. This is the usual case. |
| **Venue publican** | An admin in the generic admin (**Venue Publicans**), or an invitation from a league's admin page. | One venue name in one league. For leagues that are not linked to a pub. |

Both kinds have the same rights at their venue. Only **pub publicans** can
use the setup wizard. Rights in an archived league no longer count.

As a publican you can:

* enter results and **correct every night** at your venue, not only your
  own;
* add and remove quizmasters of your venue and give them extra rights;
* invite quizmasters by e-mail or link;
* merge duplicate teams of your league;
* set the colours and logo used on share images, the league page, the TV
  page, winner cards and certificates;
* edit the pub's public showcase and news, manage table booking and
  webhooks (when the league belongs to a pub);
* download CSV files and certificates of your league.

Only admins can grant league-wide quizmaster rights, make someone a
publican, change the league's scoring after the first night, set up an own
domain or mark table payments as paid out.

## My pub

**My pub** (`/quizmaster/pubs`, in the account menu and at the bottom of the
quizmaster page) is the starting point for everything around your pub. Each
pub you work for has a card with buttons for the social media posts, table
booking, the showcase editor and the public page. **More** holds the setup
checklist and the webhooks. Quizmasters of the pub see the same page without
the buttons that are reserved for publicans.

When an action is not allowed for your account, a link is out of date or a
form has expired, LeagueLedger shows a short explanation with a button back
to the quizmaster page.

## Setting up a new pub

The **setup wizard** (`/quizmaster/setup`, **Open setup wizard** on the
quizmaster page) walks through everything a new pub needs. Admins create the
pub in its first step; a pub publican lands directly on their pub's
checklist. Progress is saved with every step, so you can leave and come back.
After each step the page jumps to the step you were working on and shows the
result or the problem right there.

| Step | What happens | Notes |
| --- | --- | --- |
| Pub data | Name, city, website. | Created by an admin. The pub's name is also the venue name of its quiz nights. |
| Publican | Add an existing account, or invite the publican by e-mail or WhatsApp link. | Admins only. Optional. |
| League and points | Creates the pub's league and sets the league points per place (default `10, 8, 6, 5, 4, 3, 2, 1`). | A publican can create the league only for a pub that never had one and is not paused; the name is chosen automatically. The points can be changed here until the first night is published; later only an admin can change them. |
| Colours and logo | Background colour, accent colour and logo. | Same settings as on the venue page. |
| Season | Name, start, end and optional halfway date. | A publican can add a season only while the league has no running or upcoming one. |
| Quizmasters | Invite quizmasters or add existing accounts on the venue page. | Optional: skip it if you host the quiz yourself. |
| QR poster | Print the check-in poster for the tables. | Optional. |
| Trial night | A practice night to try the results form. | Optional. See below. |

The required steps are pub data, league, colours and season. When they are
done the checklist shows **Ready to play** and a link to share the league.

### Trial night

**Start a trial night** creates a draft night you can fill in like a real
one. It always stays a draft, even when you press **Publish results**: it
never appears in a table or on a public page and never awards anything (no
winner cards, no QR codes). When you are done, **Delete trial night** removes
it together with the teams that only the trial created; real teams of the
league are never touched.

## The venue page

**Manage &lt;venue&gt;** on the quizmaster page opens the venue page
(`/quizmaster/venue?league_id=<id>&venue=<name>`).

### Quizmasters and their rights

Add a quizmaster with the **username or e-mail** of their LeagueLedger
account and tick the extra rights they should have:

* **may correct all nights** at this venue, not only their own;
* **may merge duplicate teams** of the league (Teams & duplicates).

Without these rights a quizmaster enters and corrects only the nights they
hosted. You can change the rights or remove a quizmaster at any time.
Quizmasters for *all venues of the league* are listed too, but only admins
manage them.

### Invitations

People without an account are invited from the **Invite by e-mail** box, or
with **Invite by link (WhatsApp)** if you do not know their address. As a
publican you invite quizmasters for your own venue only. The mail or link
creates the account and grants the role in one step.

* A link works once and for 14 days. It stops working when it is revoked,
  resent (the new mail has a new link) or when you lose the right to invite.
* Open invitations are listed with **Resend** (or **New link**) and
  **Revoke**.
* The same address can be mailed again after 10 minutes at the earliest, and
  nobody sends more than 50 invitation mails a day.

### Colours and logo

Set the **Background colour**, the **Accent colour (frame, first place)** and
a **Logo**, then **Save look**. A PNG with a transparent background works
best; JPEG and WebP up to 5 MB are accepted. **Remove logo** goes back to the
LeagueLedger emblem. The preview shows your latest published night.

The look is used on the [winners image](share-images.md), the league page,
the pub TV page, the pub showcase, winner cards and certificates.

## Pub showcase and news

When your league belongs to a pub, the pub has a public showcase page at
`/pubs/<slug>` with the next dates, news, the latest winners and the league
table. **Edit showcase** (from the venue page, the showcase itself or
`/quizmaster/pubs`) lets you set:

* tagline, description of the quiz, address, city and website;
* Instagram and Facebook links, posts to pin, and whether to show the
  Instagram profile or the Facebook timeline (visitors load them only after a
  click);
* hashtags for posts and the lead language of the quiz;
* **News**: short messages at the top of the page with a start date and an
  optional end date.

The page also shows the code to embed the showcase on the pub's own website
(WordPress plugin or an HTML block). An **own domain** (e.g.
`quiz.your-pub.de`) is set up by an admin once you have created the DNS
record shown there. Details:
[Pub Showcase, Social Posts & Own Domains](../integrations/pub-showcase.md)
and [Website Embed, JSON & WordPress](../integrations/embed-and-wordpress.md).

## Social media posts

**Social media posts** (`/quizmaster/pubs/<id>/social`) gives ready-made
captions and images for Instagram and Facebook: the winners of a recent night
and an announcement of a planned night, in German or English. Your
quizmasters can use this page too. Dates come from the season plan.

## Table booking

**Table booking** (`/quizmaster/pubs/<id>/bookings`) lets teams reserve a
table on the showcase. As a publican you choose the mode (no reservations,
free reservations from a seat plan, or paid tickets where available), list
the tables with their seats, upload an optional seat plan picture and write a
note for guests. The page lists the bookings per planned night; you can
cancel a reservation. A table that was already paid for can only be released
by an admin. Quizmasters of the pub can see the list. Details:
[Table Booking](../integrations/table-booking.md).

Planned nights with booked tables cannot be cancelled or moved to another
day; cancel the bookings first.

## Webhooks and API keys

* **Webhooks** (`/quizmaster/pubs/<id>/webhooks`, linked from the showcase
  editor) send the results to Zapier, Make, n8n or your own website as soon as
  a night is published, corrected or taken back. Add a receiver address,
  send a test message, pause or delete it; every message is signed. Details:
  [Outbound Webhooks per Pub](../integrations/outbound-webhooks.md).
* **API keys** (`/quizmaster/api-keys`) let a website or tool read your
  league's data and, if you allow it, plan nights or create winner cards. A
  key works only for one league and only with your own rights. See
  [Public API v1 & API Keys](../integrations/public-api.md).

## Paused league

When the pub's KaufDeinQuiz subscription ends, the pub's league is paused.
All nights, tables and pages stay visible, but no new nights can be planned,
entered or photographed and no trial night can be started. Renewing the
subscription lifts the pause automatically; an admin can also change it on
the pub's admin page. See
[Pub Subscription Unlock](../integrations/entitlements.md).

## Related pages

- [Quizmaster Guide](quizmaster.md)
- [Pubs & Pub Groups](../administration/pubs.md)
- [Roles and Permissions](../administration/roles-and-permissions.md)
