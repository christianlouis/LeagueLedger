# Quizmaster: entering results

Quizmasters who do not use Quizarium enter the results of a quiz night by hand.
The form is built for phones: open **Quizmaster** in the user menu (or go to
`/quizmaster/`) right after the quiz.

The page shows one next step at a time: a first-night guide while the league
is empty, **Finish the draft** while a draft is waiting, otherwise **Enter
results**. Below, every league has its own card with large buttons (enter
results, season plan, league table, pub TV, check-in poster and, depending on
your role, social media posts, certificates, teams and the pub settings).
Posters for other venues, CSV exports and API keys are folded away under
**More**. **Recent quiz nights** lists each night with its actions (edit, night
page, winner cards, CSV).

1. Tap **Enter results**.
2. League and venue are pre-filled: from your role, or, if you may enter
   results for every venue, with the league and venue of the last night (for a
   new league the name of its pub). Check name and date.
3. Per row: team name (existing teams are suggested, new names are created) and
   the quiz points the team scored. Placement and league points are calculated
   automatically. On equal points the smaller deviation in the estimate
   question (**Estimate ±**) wins; teams that are still equal share the
   placement.
4. **Add team** adds more rows.
5. **Save as draft** keeps the night visible only to you, e.g. to finish typing
   later or to double-check. **Publish results** puts it into the league table,
   the public API and the embed. You can switch a published night back to a
   draft by saving it as a draft again.

### Score sheet mode (points per round)

If the league has **Rounds on the score sheet** set (admin → Leagues, e.g. `6`
for the Irish Rover), the form looks like the paper score sheet: one column
per round (R1 … R6), the total and the estimate deviation. Type the round
points from the sheet; the total fills itself in. If you type a total that
does not match the rounds, the form refuses to save so typos on the sheet are
caught. The round points are stored per team for later round statistics.

### Photograph the score sheet instead of typing it

When the server has a Claude API key (see below), the form shows a
**Photograph the score sheet** box above the table. On a phone the button opens
the camera directly: take one photo of the whole filled-in sheet and tap
**Read photo**.

* The photo is read by Claude (vision): team names in the order written, one
  score per round (R1 … Rn as set for the league), the total column and, if the
  sheet has one, the estimate deviation.
* The result only **prefills the form**. Nothing is saved or published: check
  every row against the paper sheet and press **Save as draft** or
  **Publish results** as usual. The rows read from the photo replace the rows
  that were in the form.
* Fields with a **yellow frame** need a look: the handwriting was hard to read,
  a value was implausible (negative or too large: left empty, never guessed;
  not a whole or half point: kept), a round is missing, or the rounds do not
  add up to the written total. The frame
  disappears once you change the field. A total that does not match the rounds
  is kept on purpose, so the usual sum check refuses to save until it is fixed.
* Names are matched to the league's teams with the same rules as typing
  (case, umlauts, articles, punctuation and stored aliases from team merges are
  ignored), so "die quizbären" books the existing team "Quizzly Bears" if that
  spelling was merged before. Unknown names stay as new teams, are marked
  **new team** and trigger the usual "Is this a team you already know?" check.
* If reading fails (no key, API error, timeout, blurry photo) you get a short
  message and the form stays usable for typing.

Photos: JPEG, PNG, WebP or HEIC, at most 10 MB (PNG, WebP and HEIC at most
25 megapixels). **The photo is sent to Anthropic (Claude API) to read it and is
not stored by LeagueLedger.** Before sending, it is processed in memory only:
rotated upright, scaled down to 2048 px on the long side and re-encoded without
EXIF data (no location or device information). The privacy policy mentions this
processing. Each user can read at most 10 photos per hour (and upload at most 30
per hour; in-process limits, see `WEB_CONCURRENCY`). Only users who may enter or
correct results for that league and venue can use it, and not in a league whose
pub subscription has ended.

The upload needs a `Content-Length` header (every browser sends one for a form
upload); chunked uploads are refused before they are read. The API call has a
55-second timeout and no retries so it fits behind a reverse proxy with the
usual 60-second read timeout.

Configuration (environment):

| Variable | Purpose |
|---|---|
| `ANTHROPIC_API_KEY` | Claude API key. Without it the photo box is hidden and `/quizmaster/results/scan` only answers with a friendly message. |
| `SCORE_SHEET_MODEL` | Model id, default `claude-sonnet-5-5`. |
| `SCORE_SHEET_EFFORT` | Effort level (`low`, `medium`, `high`, `xhigh`, `max`), default `low`. Transcribing a table needs no long thinking; higher levels are slower and may hit the timeout. |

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

### Invitations by e-mail

People without an account yet are invited by e-mail (**Invite by e-mail** box):

* admins on the league page (`/admin/leagues/<id>`: league-wide quizmaster, or
  quizmaster / publican of a venue typed in), on the pub page
  (`/admin/pubs/<id>`: publicans of the pub) and on `/quizmaster/venue`;
* publicans on `/quizmaster/venue`, for quizmasters of their own venue only.

The mail ("Du bist eingeladen: Quizmaster im Irish Rover") carries a link that
creates the account, or uses the account that is logged in (also after signing
in with Authentik or another login), and grants the role in one step. An
account created this way needs no extra e-mail confirmation. If an account with
the invited address already exists, it gets the role.

A link works once and for 14 days. It stops working when it is revoked, when
it is resent (the new mail has a new link) or when the person who sent it loses
the right to invite. Open invitations are listed under the form with **Resend**
and **Revoke**. The same address can be mailed again after 10 minutes at the
earliest, and nobody sends more than 50 invitation mails a day.

## Publicans: the venue owners

A **publican** owns a venue in a league (at the Irish Rover: Ralf and Neil).
An administrator makes someone a publican in the admin panel under
**Venue Publicans** (`/admin/venue_publican`): user, league and the venue name
exactly as it appears on the quiz nights.

Publicans

* enter results like a quizmaster and see **every** quiz night at their venue,
  not only their own, and can correct each of them;
* open **Manage &lt;venue&gt;** on the quizmaster page (`/quizmaster/venue`) to add
  quizmasters (by the username or email of their LeagueLedger account) and
  remove them;
* hand out extra rights per quizmaster: **may correct all nights** at the venue
  and **may merge teams** (Teams & duplicates);
* merge duplicate teams of the league themselves.

A quizmaster without extra rights enters and corrects only the nights they
hosted. League-wide quizmaster grants (no venue) stay with the admins.
Building quizzes with Quizarium is optional: quizmasters can prepare their
quiz with any tool and only enter the results here.

Every save of a quiz night is logged with user and time (**Changes** at the
bottom of the edit page): created, saved as draft, updated, published, back to
draft.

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

## Same team, different spelling

On paper teams write their name differently from night to night. LeagueLedger
helps in three ways:

* **Trivial differences never create a new team.** Case, umlauts
  (`Bärs` = `Baers`), accents, punctuation and a leading *The/Die/Der/Das/Team*
  are ignored when matching a typed name.
* **Look-alike names ask first.** If a new name looks like an existing team
  (e.g. *Quizly Bears* vs. *Quizzly Bears*), the form shows "Is this a team you
  already know?". Correct the name to book the existing team, or tick
  **Yes, these are new teams** and save again.
* **Merge duplicates.** Admins, publicans and quizmasters with the merge
  right open **Teams & duplicates** on the quizmaster
  page (`/quizmaster/teams`). It lists likely duplicates and merges two teams:
  results, players, QR points and members move to the team that stays, and the
  old spelling is remembered as an alias, so it books the right team next time.
  Two teams that both have a result on the same quiz night cannot be merged;
  fix that night first.

## Night page and WhatsApp text

Every published quiz night has its own page at `/leaderboard/nights/<id>`
(linked from **Recent quiz nights** on the leaderboard and **Night page** on the
quizmaster page). It shows the placements, the points per round (score sheet
mode), the estimate deviation, the league points and how each team moved in the
season table (▲/▼, *new*).

Under **Share the result** there is a ready-made text for the pub's WhatsApp
group: date, quizmaster, the top three and the link to the page. **Copy text**
puts it on the clipboard, **Open in WhatsApp** opens it in WhatsApp directly.
Drafts have no public page; whoever may edit the draft sees a preview.
