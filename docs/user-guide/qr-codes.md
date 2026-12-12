# QR Codes

At the pub you meet three kinds of QR codes. They are scanned the same way
but do different things:

| Code | Where it comes from | What scanning it does |
| --- | --- | --- |
| **Point code** | Printed by the league's admin, handed out by the quizmaster | Books QR-code points and/or an achievement for your team. |
| **Winner card** | Business card for 1st, 2nd and 3rd place and the estimate question of one night | Registers your team as the winner; then lets your team mates join the team. |
| **Check-in poster** | On the table or wall of the venue | Puts you on tonight's player list for your team. |

The check-in poster is explained in
[Seasons & Player Table](seasons-and-players.md). This page covers point
codes and winner cards. Admins and quizmasters: see
[QR Code Management](../administration/qr-code-management.md).

!!! note "QR codes do not decide the table"
    League points come from the score sheet, not from codes. QR-code points
    are shown separately and only break ties between teams that are otherwise
    equal, and only if the league switches that on. See
    [Points & Achievements](points-and-achievements.md).

## Scanning

Any of these work:

- **The phone's camera app.** Every code is a link to `/redeem/<code>` on
  your LeagueLedger site; open it.
- **Scan QR Code** in the top menu (`/dashboard/scan`). The page uses your
  browser's camera; pick another camera from the list if needed. If there
  is no camera, type the code into the field below the viewfinder.
- **The Dashboard** has the same scan button and a box to type a code.

If you are not logged in, you are sent to the login (or registration) and
come straight back to the code afterwards.

In the installed app, codes scanned without a network connection are kept on
the phone and offered again once you are back online; nothing is lost.

## Redeeming a point code

1. Scan the code. The page shows the points it is worth.
2. Pick the team that should get it: one of your teams in the code's league,
   a team that nobody has registered yet (you become its captain), or type
   the name of a new team.
3. Press *Redeem Points*. The points appear as QR-code points on the team page and in the
   table; an achievement appears on the team page.

Rules:

- A code belongs to one league; only teams of that league can redeem it.
- Each code counts **at most once per team and once per player**, even if it
  allows several redemptions in total.
- Most codes can be redeemed only once in total. Some allow a fixed number
  of redemptions or have an expiry date.
- A code linked to a quiz night also puts you on that night's player list.

## Winner cards

At the end of a night the quizmaster can hand out winner cards: a stack of
identical cards for 1st, 2nd and 3rd place and for the winner of the
estimate question. Every player of the team gets one.

- **The first scan** registers the card for a team. Pick your team, an
  unregistered team or type a new name, as with a point code, and press
  *Register team*. Place cards
  carry no points (your place is already on the score sheet); the estimate
  card gives the achievement "Won the estimate question".
- **Every later scan** of the same card makes the scanning player a member of
  that team and puts them on the night's player list, with one tap. If the
  team already had members before the card was registered, a later scan
  sends a join request to the captain instead; you are still recorded as
  present that night.
- One card works for up to **12 players** and until the end of the day
  **seven days after the night**.
- You cannot join through a card if you already played for another team
  that night.
- Cards of a cancelled night stop working.

If a card was registered by the wrong team, the quizmaster can reset it.

## Messages you may see

| Message | Meaning |
| --- | --- |
| Invalid Code | The code does not exist. Check a typed code for typos. |
| Code Already Used / Code Used Up | The code has no redemptions left. |
| Already Redeemed | Your team, or you with another team, already redeemed this code. |
| Expired Code | The code's expiry date has passed. |
| Team Selection Required | Pick a team or type a new team name. |
| Too Many Attempts | Too many scans in a short time from your device; wait a minute. |

If a code still does not work, ask the quizmaster: they can check the code
and its redemptions.
