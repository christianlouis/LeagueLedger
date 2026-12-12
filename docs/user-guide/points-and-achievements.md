# Points & Achievements

LeagueLedger keeps three kinds of points apart:

| Points | Where they come from | What they decide |
|---|---|---|
| **Quiz points** | The score sheet of a quiz night (total, or the sum of the rounds) | The placement on that night |
| **League points** | The placement on a night, through the league's points scheme | The league table |
| **QR-code points** | QR codes a team redeems (see [QR Codes](qr-codes.md)) | Shown in the table; a tiebreaker only if the league switches it on |

Only **published** quiz nights count. Drafts, planned, cancelled and trial
nights never change a table, a rank or a badge.

## From score sheet to league points

1. The quizmaster enters each team's quiz points (and the round points, if the
   league has rounds on the score sheet), by hand, from a photo of the sheet or
   via the results webhook. See [Quizmaster Results](quizmaster.md).
2. LeagueLedger derives the placements itself: more quiz points rank higher. On
   equal points the smaller deviation in the estimate question wins; a team
   with a deviation beats one without. Teams that are still level share the
   place, and the next place is skipped (1, 2, 2, 4).
3. Each team gets the league points for its place from the league's
   **points scheme**.

### Points schemes

A points scheme is a list of league points per place. The default is:

```text
10, 8, 6, 5, 4, 3, 2, 1
```

The last value applies to every lower place, so every team that plays gets at
least 1 point. Teams sharing a place get the full points of that place.

Admins set the scheme per league under **Admin → Leagues → league →
League points per place** (publicans also in the setup wizard, before the
first night). Rules: whole numbers, none negative, a lower place never gets
more than the place above, at most 30 entries. A scheme such as `3, 2, 1, 0`
gives nothing below third place.

!!! warning "Changes apply retroactively"
    Tables are always calculated from the stored quiz points, so a new scheme
    or tie rule changes past standings too. The form asks for confirmation
    when published nights are affected and logs the change in the league's
    **Scoring changes** history.

### Ranking in the table

The league table orders teams by:

1. league points,
2. total quiz points (like goal difference),
3. QR-code points, only if the league's **Tie rule** is set to
   "quiz points, then QR-code points, then wins",
4. number of wins.

Teams equal on all of these share the rank. With the league's **Guest list**
setting (e.g. 3), teams with fewer nights than that and no win are listed
below the table as guests, without a rank; the check uses the team's whole
history, so regulars do not become guests at the start of a season.

Players earn, on every night they played, the league points their team earned
that night. See [Seasons & Player Table](seasons-and-players.md).

## Ranks

Every team climbs named ranks with its **all-time** league points in the
league. A rank is never lost again. The team page shows the current rank, the
points to the next one and a progress bar; the league page lists all ranks.

Default ranks, as multiples of the points for a win (10 with the default scheme):

| Rank | Multiple | Points (default scheme) |
|---|---|---|
| Rookies | 0 | 0 |
| Contenders | 1 | 10 |
| Regulars | 3 | 30 |
| Brainboxes | 6 | 60 |
| Quiz sharks | 10 | 100 |
| Masterminds | 15 | 150 |
| Legends | 25 | 250 |
| Hall of Fame | 40 | 400 |

Admins can replace them per league in the **Ranks** field, one rank per line as
`points: name`, e.g. `0: Rookies`. Up to 12 ranks, names up to 40 characters,
the lowest must start at 0 and no two ranks may share a threshold. Leave the
field empty to use the defaults.

## Badges

Badges are calculated from a team's published nights every time the team page
(`/teams/<id>`) is shown; nothing is stored. Correcting a result corrects the
badges, and new badges also apply to old nights. Earned badges are shown in
colour with how often and since when; open ones are greyed out as a goal.

| Badge | Earned for |
|---|---|
| Champions | Winning a quiz night |
| So close | Finishing second (at least 2 teams) |
| On the podium | Finishing third (at least 3 teams) |
| Clear winner | Winning by 2 or more quiz points |
| Back to back | Winning two of the team's nights in a row |
| Nerves of steel | Winning a night that was tied on quiz points (decided by the estimate question) |
| Teacher's pet | Best (or joint best) score in every round of a night |
| Estimate ace | Closest to the estimate question, or winning the estimate winner card |
| Comeback | Top three (at least 4 teams) right after finishing in the bottom third |
| Familiar faces / Part of the furniture / Old hands / Living legends | Playing 5 / 10 / 25 / 50 quiz nights |
| Red lantern | Finishing last (at least 3 teams). Someone has to. |

## Winner cards

At the end of a night the quizmaster can print **winner cards** from the
quizmaster page: one QR code each for 1st, 2nd and 3rd place and for the winner
of the estimate question, ten identical business cards per prize on one A4
sheet.

- The **first scan** binds the card to a team (a new or an existing one) and
  records it. Place cards carry **no extra league points**: those come from the
  score sheet. The estimate card gives the team the achievement "Won the
  estimate question", which counts for the *Estimate ace* badge.
- **Every later scan** makes the scanning player a member of that team (up to
  12 players per card) and puts them on the night's player list. If the team
  already had members, a join request goes to the captain instead.
- Cards work until the end of the day **one week** after the night, and stop
  working if the night is cancelled. Quizmasters can reset a card that was
  bound to the wrong team.

## QR-code points and achievements

QR codes can carry points and an achievement name (e.g. a bonus round or a
special prize). Redeeming one books the points for the team and, if set, adds
the achievement to the team. See [QR Codes](qr-codes.md).

## Certificates

For each season, quizmasters, publicans of the league and admins can download
PDF certificates at **Quizmaster → Certificates** (`/quizmaster/certificates`):

- **Halfway champion** for the leader(s) at the halfway date, once it has passed;
- **Season** certificates for places 1–3, final after the season ends and
  marked *Provisional* before that.

Teams sharing a place each get one; guests get none. The certificates use the
pub's colours and logo.
