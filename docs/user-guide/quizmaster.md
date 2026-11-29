# Quizmaster: entering results

Quizmasters who do not use Quizarium enter the results of a quiz night by hand.
The form is built for phones: open **Quizmaster** in the user menu (or go to
`/quizmaster/`) right after the quiz.

1. Tap **Enter results**.
2. League and venue are pre-filled from your role. Check name and date.
3. Per row: team name (existing teams are suggested, new names are created) and
   the quiz points the team scored. Placement and league points are calculated
   automatically; teams with equal points share the placement.
4. **Add team** adds more rows. Tap **Save results**.

You can correct your own quiz nights later via **Edit** on the quizmaster page.
Results delivered by Quizarium cannot be edited here; they are corrected by a
new delivery from Quizarium.

## Getting the role

An administrator grants the role in the admin panel under
**League Quizmasters** (`/admin/league_quizmaster`): pick the user, the league
and optionally a venue. Without a venue the quizmaster may enter results for
every venue of that league. Admins can always enter results.

Users sign in as usual: Authentik for the team, or any of the configured social
logins for external quizmasters.

## Venue leagues

Create one league per venue (e.g. *Irish Rover*) and give every quizmaster
hosting there the role for that league and venue. The leaderboard of that
league counts the quiz nights of all quizmasters. If a league spans several
venues, the leaderboard offers a venue filter.

## League scoring

Every quiz night awards **league points by placement**; the quiz points only
break ties (like goal difference in the Bundesliga).

| Placement | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 and below |
|---|---|---|---|---|---|---|---|---|
| League points (default) | 10 | 8 | 6 | 5 | 4 | 3 | 2 | 1 |

* Equal quiz points share the placement and its league points (1, 2, 2, 4).
* Leaderboard order: league points, then total quiz points, then wins, then
  team name. Columns: Rank, Team, League points, Quiz points, Wins,
  Participations, QR points.
* QR-code points are shown separately and do not change the ranking unless the
  league enables *QR points as tiebreaker* (then they count after quiz points).
* Admins change the table per league in the admin panel under **Leagues**:
  `placement_points` takes a list such as `[10, 8, 6, 5, 4, 3, 2, 1]` (or
  `10, 8, 6, ...`); the last value applies to every lower placement. Leave it
  empty for the default. `qr_points_tiebreaker` switches the QR tiebreaker.
