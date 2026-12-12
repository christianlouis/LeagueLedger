# QR Codes

At the pub you meet three kinds of QR codes. They are scanned the same way
but do different things:

| Code | Where it comes from | What scanning it does |
| --- | --- | --- |
| **Check-in poster** | On the table or wall of the venue, the same code every week | Puts you on tonight's player list for the team you play with. |
| **Winner card** | Business cards for 1st, 2nd and 3rd place and the estimate question of one night | Registers your team as the winner; then lets your team mates join the team. |
| **Point code** | Printed by the league's admin, handed out by the quizmaster | Books QR-code points and/or an achievement for your team. |

Admins and quizmasters: see
[QR Code Management](../administration/qr-code-management.md).

!!! note "QR codes do not decide the table"
    League points come from the score sheet, not from codes. QR-code points
    are shown separately and only break ties between teams that are otherwise
    equal, and only if the league switches that on. See
    [Points & Achievements](points-and-achievements.md).

## Scanning

Any of these work:

- **The phone's camera app.** Every code is a link to your LeagueLedger site
  (`/checkin/…` or `/redeem/<code>`); open it.
- **Scan QR Code** in the top menu (`/dashboard/scan`, short `/scan`). The
  page uses your browser's camera; pick another camera under *Select Camera*
  if needed. It only follows LeagueLedger codes and refuses links to other
  websites ("This is not a LeagueLedger code."). Without a camera, type the
  code into *Or enter code manually* below the viewfinder.
- **The Dashboard** has the same scan button and a box to type a code.

If you are not logged in, you are sent to the login (or registration) and come
straight back to the code afterwards.

!!! tip "No signal in the pub?"
    Once you have opened LeagueLedger on your phone before, its own
    **Scan QR Code** page also works without a connection (the phone's camera
    app does not): scanned codes and check-ins are saved on the phone and
    offered under *Saved offline scans* as soon as you are back online.
    Nothing is lost, and redeeming a saved code twice does no harm. See
    [App, Notifications & Wallet](phone-app.md#offline-scans).

## Checking in at the table

The check-in poster carries one permanent code per league and venue. Scan it
on the quiz night:

1. Log in if asked. You land on **Check in for tonight**.
2. Under *Which team are you playing for tonight?* pick one of your teams
   (the first one is preselected). Otherwise:
    - *Already on the score sheet, but not registered yet? That's us:* picks
      a team nobody has registered yet; you become its captain
      (see [Teams](teams.md#claiming-a-team)). If you already have teams,
      this list opens with *Playing for a different team tonight?*.
    - *Or register a new team:* type the name. A name typed here wins over
      the team picked above. If an open team of that name exists you join
      it; if a closed one exists, you are asked to send a join request
      instead.
3. Press **Check in**. You see "You're checked in!".

You are now on tonight's player list for that team, which puts you in the
[player table](seasons-and-players.md#player-table) once the results are
published. You also get access to the night's questions and answers, where
the quiz provider offers them.

- **Wrong team?** Scan again and pick another one: you are moved, you are
  never on two teams for the same night.
- Check in **on the night itself**: the check-in counts for the quiz night of
  that day at that venue. If the quizmaster has not planned a night for the
  day, the check-in opens one.
- If the pub's league is paused, the page says "Check-in is closed".
- "Invalid check-in code" means the link was damaged or copied incompletely;
  scan the poster again.

After checking in, the page offers the [mail after the quiz
night](phone-app.md#mail-after-the-quiz-night) and links to the player table
and your team page.

## Redeeming a point code

1. Scan the code. **QR Code Redemption** shows the points it is worth.
2. Pick the team that should get it: one of your teams in the code's league,
   a team that nobody has registered yet (you become its captain), or type the
   name of a new team.
3. Press **Redeem Points**. The confirmation page shows the points and, if
   the code carries one, the achievement. The points appear as QR-code points
   on the team page and in the leaderboard.

Rules:

- A code belongs to one league; only teams of that league can redeem it.
- Each code counts **at most once per team and once per player**, even if it
  allows several redemptions in total.
- Most codes can be redeemed only once in total. Some allow a fixed number of
  redemptions or have an expiry date.
- A code linked to a quiz night also puts you on that night's player list.

## Winner cards

At the end of a night the quizmaster can hand out winner cards: a stack of
identical cards for 1st, 2nd and 3rd place and for the winner of the estimate
question, so every player of the team can take one.

- **The first scan** registers the card for a team. The page says
  *Congratulations!* with the prize. Pick your team, an unregistered team or
  type a new name, as with a point code, and press **Register team**. Place
  cards carry no points (your place is already on the score sheet); the
  estimate card gives the achievement "Won the estimate question".
- **Every later scan** of the same card shows "This card belongs to team …".
  One tap on **Join …** makes you a member and puts you on the night's player
  list. If the team already existed with members before the card was
  registered, the button says **Ask to join …** instead: you are on the
  player list at once, and the captain gets a join request.
- One card works for up to **12 players** and until the end of the day
  **seven days after the night**. After that the card shows *Expired Code*;
  ask your captain to approve a join request from the team page instead.
- You cannot use a card of another team if you already played for a
  different team that night ("Already playing for another team").
- Cards of a cancelled night stop working.

If the card was registered by a team other than the one the results name for
that place, the page shows a note. The quizmaster can reset a card that went
to the wrong team.

## Messages you may see

| Message | Meaning |
| --- | --- |
| Invalid Code | The code does not exist. Check a typed code for typos. |
| Code Already Used / Code Used Up | The code has no redemptions left (for a winner card: 12 players have used it). |
| Already Redeemed | Your team, or you with another team, already redeemed this code. |
| Expired Code | The code's expiry date has passed, or the winner card's week is over. |
| Quiz night cancelled | The night of this winner card was cancelled. |
| Already playing for another team | You are on another team's list for that night. Ask the quizmaster if this is wrong. |
| Team Selection Required | Pick a team or type a new team name (at least 2 characters). |
| Too Many Attempts | Too many scans in a short time from your network; wait a minute. |

If a code still does not work, ask the quizmaster: they can check the code and
its redemptions.
