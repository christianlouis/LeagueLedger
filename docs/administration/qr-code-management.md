# QR Code Management

LeagueLedger has three kinds of QR codes. They look alike on paper but are
managed in different places:

| Kind | Who manages it | Where | What a scan does |
| --- | --- | --- | --- |
| **Point codes** in QR sets | Admins | `/qr/` | Books points and/or an achievement for the scanning player's team. |
| **Winner cards** per quiz night | Whoever may enter or correct the night | Quizmaster page, season plan | Registers the placed team, then lets its players join it. |
| **Check-in code** per venue | Quizmasters, publicans | **Quizmaster → Player check-in poster** | Puts the player on tonight's player list for their team. |

The check-in code is described in
[Seasons & Player Table](../user-guide/seasons-and-players.md); this page
covers the first two.

!!! important "Set `LEAGUELEDGER_BASE_URL`"
    Point codes and their PDF encode `LEAGUELEDGER_BASE_URL` + `/redeem/<code>`.
    Without the variable the codes use the address of the request that
    creates them, which behind a reverse proxy can be an internal `http://`
    address that phones cannot open. Winner cards follow the same rule.

## Point codes and QR sets (admins)

All routes under `/qr/` except the image route `/qr/code/<code>` are admin-only.

1. Open **QR Code Management** (`/qr/`) and pick the league. Codes always
   belong to a league; teams of other leagues cannot redeem them.
2. **Create QR Set**: name and optional description. The *Common Templates*
   only prefill these two fields; they do not create codes.
3. Open the set and **Add QR Code**: title (e.g. "1st Place"), points
   (decimals allowed), optional achievement name, "achievement only", and a
   description. The quick templates prefill typical place codes.
   A code with the "achievement only" box ticked is saved with `0` points
   and never books points when it is redeemed.
4. **Generate PDF** (`/qr/sets/<id>/pdf`): an A4 sheet with the set's *admin
   QR code* at the top and two codes per row, each with title, points and the
   start of the code.

Each code is a random 256-bit token (`secrets.token_urlsafe(32)`), so codes
cannot be guessed. **Generate Quick QR Code** on the dashboard creates a
single code with the given points outside any set and returns it as a PNG.

### Linking a set to a quiz night

The admin QR code on the PDF (or on the set page) opens
`/qr/admin-link/<signed code>`. Admins pick an existing night of the set's
league, or type a name to create a new one, and every code of the set is
linked to that night. Cancelled nights and setup-wizard trial nights cannot be
linked. A code linked to a night also puts the redeeming player on that
night's player list. The admin code is signed with `SECRET_KEY`; issuing it
and linking are both logged in the audit log.

### Limits, expiry and deactivation

The set page form creates single-use codes without expiry. Further settings
are edited per code in the generic admin under **QR Codes**
(`/admin/qr_code/<id>`):

| Field | Effect |
| --- | --- |
| `max_uses` | Empty or `1`: one redemption in total. `n > 1`: up to *n* redemptions. |
| `expires_at` | After this time the code shows "Expired Code". |
| `points`, `achievement_name` | What a redemption books (points for the team, achievement on the team page). |

Whatever `max_uses` says, a code is redeemed **at most once per team and once
per user**. The limits are enforced by the database (a conditional update plus
unique constraints), so two phones scanning at the same moment cannot exceed
them.

There is no "inactive" switch. To stop a code, set `expires_at` to a past
time. **Deleting** a code in `/admin/qr_code` also revokes the points it gave:
the redemption rows stay as an audit record, but no longer count. **Delete Set** on the set page removes the set and every code of it that
nobody has redeemed; those printed codes stop working. Codes that were
redeemed, earned an achievement or are bound to a team are kept without a set,
so no team loses points.

### Redemption history

Every redemption is a row in **QR Redemptions (audit)**
(`/admin/qr_redemption`): code, user, team, league, points, time, source and
client IP. These rows are the source of truth for QR points on the
leaderboard and team pages. QR points are shown separately from league points
and only affect the ranking if the league uses *QR points as tiebreaker*
(see [League Management](league-management.md)).

### What players see

Scanning opens `/redeem/<code>`. Players who are not signed in are sent to the
login and come straight back. They then pick one of their teams in the code's
league, an unclaimed team, or type a new team name. Lookups are limited to 30
per minute and redemptions to 10 per minute per client. Typed codes can be
entered on `/redeem/scan`.

## Winner cards

Winner cards are printed business cards (85 × 55 mm, ten per A4 sheet) for
the **1st, 2nd and 3rd place** and the **estimate question** of one quiz
night. All cards of one prize carry the same code; the team hands one to each
player.

**Printing.** On the quizmaster page and, for planned nights, in the season
plan, every night you may enter or correct has a **Print winner cards** button
(`POST /quizmaster/events/<id>/winner-cards`), so the cards can be printed
before the quiz. The first click creates the night's four codes, later clicks
print the same codes again. An API key with the *Create winner cards* right
can create them too (see [Public API v1](../integrations/public-api.md)). The cards use the venue's share-image colours and logo. Not available
for cancelled nights and setup-wizard trial nights.

**Scanning.**

- The **first scan** binds the card to a team: a team of the player, an
  unclaimed team or a new one. This is booked once like a normal redemption.
  Place cards carry **no points** (league points come from the score sheet);
  the estimate card gives the achievement "Won the estimate question", shown
  as the *Estimate ace* badge.
- **Every later scan** makes the scanning player a member of that team and
  puts them on the night's player list. If the card was bound to a team that
  already had members, later scans send a join request to the captain
  instead; the player is still recorded as present.
- One card works for up to 12 players and until the end of the day **seven
  days after the night**. Moving the night moves the expiry with it. Cards of
  a cancelled night stop working.
- A player who already played for another team that night is refused.

**Checking and resetting.** The quizmaster page shows which team registered
which card and warns when a place card went to a team that is not on that
place in the results. **Reset** unbinds a card that went to the wrong team:
its achievement and redemption go, the uses start from zero, memberships
created with it stay. Resetting is also possible after the night was
cancelled.

## Related pages

- [QR Codes](../user-guide/qr-codes.md)
- [Event Management](event-management.md)
- [Roles and Permissions](roles-and-permissions.md)
- [Winners Image](../user-guide/share-images.md)
