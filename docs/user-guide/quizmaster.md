# Quizmaster: entering results

Quizmasters who do not use Quizarium enter the results of a quiz night by hand.
The form is built for phones: open **Quizmaster** in the user menu (or go to
`/quizmaster/`) right after the quiz.

1. Tap **Enter results**.
2. League and venue are pre-filled from your role. Check name and date.
3. Per row: team name (existing teams are suggested, new names are created) and
   league points. Rank is optional; without it the rank follows the points.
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
league adds up the points of all quizmasters (and QR codes). If a league spans
several venues, the leaderboard offers a venue filter.
