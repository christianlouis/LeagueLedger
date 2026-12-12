# Seasons, halfway standings and the player table

Built for pub quiz leagues that play one season per year (January to
December), announce the halfway standings at the last quiz in June, and keep
two tables: one for teams and one for individual players.

## Seasons

A season is a date window for the tables. Admins create it on the league's
admin page (**Admin → Manage Leagues → league → Seasons**): name, start, end
and an optional halfway date. Pub publicans can add a season in the
[setup wizard](publican.md#setting-up-a-new-pub) while the league has no
running or upcoming one. Without a halfway date LeagueLedger uses the end of
the month around the season's midpoint, which is **30 June** for a calendar
year.

* The tables show the **current season** by default: the season that
  contains today; otherwise the latest one that has started; otherwise the
  next one. Without any season they show all time.
* **Whole season / Halfway standings** switches between the full season and
  every quiz night up to the halfway date.
* "All time", "This month" and "This week" are still available.
* Deleting a season deletes only the date window, never results.

Print the halfway table for the announcement with **Print view** on the
leaderboard, or with **Print halfway** in the season row on the league's admin
page (`/embed/leagues/<slug>?season=<id>&stage=halfway&print=1`).
Certificates for the halfway champion and the season winners are described in
the [Quizmaster Guide](quizmaster.md#certificates).

## Team table

League points per quiz night by placement (default 10, 8, 6, 5, 4, 3, 2, 1;
every lower placement gets the last value), ties broken by quiz points, then
wins. The scheme is set per league; see
[League scoring](quizmaster.md#league-scoring).

## Player table

Teams at a pub quiz are fluid. LeagueLedger therefore links a player to a
team **per quiz night**, not for good. On every night a player played, they
get the league points their team earned that night, whichever team that was.
Ties: quiz points, then wins.

Players get onto a night in four ways:

1. **Check-in QR code (recommended).** Each venue has one permanent check-in
   code. Quizmasters print it from **Quizmaster → Player check-in poster** and
   put it on the tables. Players scan it, log in once, and pick the team they
   play for tonight: one of their teams, a team that is already on the score
   sheet but not registered yet ("that's us"), or a new team. Scanning again
   moves the player to another team for that night.
2. **Quizmaster form.** Each result row has an optional *Players* field
   (comma-separated names). Use the same spelling every week. A name that
   equals a registered username (case does not matter) is linked to that
   account. Names that are not linked appear shortened in public, e.g.
   "Anna M.".
3. **Winner cards.** Scanning the card of a placed team puts the player on
   that night's list for the team.
4. **Redeeming a QR code** that an admin linked to a quiz night also records
   the player for that night.

A player can be on one team per night. Linked players appear under their
current display name. Players who set their points to *private* in their
privacy settings are left out of the public player table and its CSV
download.

## Teams registering themselves

Teams created by the quizmaster (by typing results) have no members. The
first player who claims such a team, through the check-in, a winner card or a
point QR code, becomes its owner and captain. New teams can be registered
right on the claim page; no detour through the teams page is needed. Not
logged in? The QR link sends the player to the login and straight back to the
code afterwards.
