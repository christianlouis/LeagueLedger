# Quizmaster Guide

This page is for quizmasters: the people who host a quiz night and enter its
results. Publicans (pub owners) can do everything described here for their
own venue and more; their extra tasks are in the [Publican Guide](publican.md).
Administrators find the background in
[Event Management](../administration/event-management.md) and
[Roles and Permissions](../administration/roles-and-permissions.md).

## Getting access

You need a LeagueLedger account (local or social login) and the
**quizmaster role** for a league, either for one venue or for every venue of
the league. You get it in one of three ways:

* an **invitation** by e-mail or as a link (for example via WhatsApp) from an
  admin or from the publican of your venue. Opening the link creates your
  account, or uses the account you are signed in with, and grants the role in
  one step. A link works once and for 14 days. If an account with the invited
  e-mail address already exists, that account gets the role;
* the **publican** of your venue adds your existing account by username or
  e-mail on their venue page;
* an **admin** grants the role directly (see
  [User Management](../administration/user-management.md#granting-roles)).

Only admins grant the role for *every* venue of a league (league-wide
quizmaster). Rights in an archived league no longer count.

Once you have the role, **Quizmaster** appears in the main menu (first entry
on phones) and in the user menu, and signing in takes you straight to the
quizmaster page at `/quizmaster/`.

## The quizmaster page

The page always leads with the next step.

**Enter results** (top right) opens the results form. While a draft is
waiting, a **Finish the draft** card sits below it; while there is no night
yet, the page explains the first night in three steps.

Every league you work in has its own card with the venues you cover (or
*All venues*) and large buttons:

| Button | What it does |
| --- | --- |
| Enter results | The results form for this league. |
| Season plan | Plan quiz nights in advance (`/quizmaster/schedule`). See [Planning nights](#planning-nights). |
| League table | The league's public table. |
| Pub TV | Full-screen table for a TV in the pub (`/leagues/<slug>/tv`). |
| Check-in poster | The printable check-in QR code, when the league has exactly one venue for you. |
| Social media posts | Ready-made posts and images for the pub's Instagram and Facebook. Only when the league belongs to a pub you work for. |
| Certificates | Printable certificates for the season winners. See [Certificates](#certificates). |
| Teams & duplicates | Merge teams that were typed with two spellings. Only with the *may merge teams* right. |
| Manage &lt;venue&gt; | Only for publicans: their venue page. |

**More: posters, exports, interfaces** folds out the rest: the check-in
poster of every venue (with rights for every venue you can create one for a
new venue), the CSV downloads of the season tables
(see [CSV downloads](#csv-downloads)) and the API keys for websites and tools
that read this league's data
(see [Public API v1 & API Keys](../integrations/public-api.md)).

**Recent quiz nights** shows the latest 20 nights you may see: the nights you
entered yourself, plus every night of your venue if you have the *may correct
every night* right. Drafts are marked **Draft**. Per night:

* **Print winner cards**: printable QR cards for the placed teams
  (see [Winner cards](#winner-cards));
* **Night page**: the public page with the WhatsApp text;
* **CSV**: the night's results as a spreadsheet;
* **Edit**: correct the night (only if you may).

If a league's pub subscription has ended, a yellow box says that the league
is paused: everything stays visible, but no new nights can be planned or
entered until the subscription is active again.

## Before the night

### Planning nights

The **Season plan** (`/quizmaster/schedule`) announces nights in advance. They
appear on the league page, the pub page, the embed widget and the league's
calendar feed. Plan a series with venue, name, first date, start time
(default 19:00), an interval in days (default 14) and either an end date or a
number of dates; optionally the quizmaster's name (shown publicly).

Per planned night you can change the day, the time, the quizmaster's name
and the **question set** (e.g. `117`), cancel or restore it, print its winner
cards and jump to **Enter results** with the form already filled in. If the
question set was already played by some teams of the league, the plan warns
you. The rules for moving and cancelling are in
[Event Management](../administration/event-management.md#planning-the-season).

When the league belongs to a pub, the venue is always the pub's name and
cannot be typed.

### Check-in poster

Each venue has one permanent check-in QR code. Print it from **Player
check-in poster** on the quizmaster page and put it on the tables. Players
scan it, sign in and pick the team they play for tonight; this puts them on
the night's player list (see
[Seasons & Player Table](seasons-and-players.md#player-table)). The first
check-in of the evening opens the night if none was planned.

League-wide quizmasters see a small form to create the poster for any venue
name.

### Winner cards

**Print winner cards** creates printable business cards (85 × 55 mm, one A4
sheet of ten per prize) with a QR code for the **1st, 2nd and 3rd place** and
the **estimate question**. Print them before the night from the season plan
or afterwards from the quizmaster page; printing again gives the same codes.
Hand each placed team its card. The first scan registers the card to a team,
later scans let the team's players join it.

The quizmaster page shows which team registered which card and warns when a
place card went to a team that is not on that place in the results. **Reset
card** unbinds a card that went to the wrong team. Details:
[QR Codes & Winner Cards](../administration/qr-code-management.md#winner-cards).

## Entering results

The form (`/quizmaster/results/new`) is built for phones. Open it right after
the quiz.

The form is safe to use in a hurry: **Enter** jumps to the same field of the
next team instead of sending the form, the buttons lock after the first tap,
and sending the same results twice (double tap, weak Wi-Fi, back and send
again) keeps one night instead of booking a second one. On a phone the team
names stay in place while you swipe through the rounds.

1. **League** and **Venue** are pre-filled: from your role or, if you may
   enter results for every venue, with the league and venue of the last night
   (for a new league the name of its pub). Check the **Quiz
   night** name (default "Pub Quiz"), the **Date** and the **Quizmaster** name.
2. **Question set (optional)**: the number of the question set you used. Team
   pages show which sets a team already knows.
3. Per row: the **Team** name and its **Quiz points**. Existing teams of the
   league are suggested while you type; a new name creates a new team when you
   save. **Estimate ±** is the deviation in the estimate question, used as the
   tie-break.
4. **Players (optional)**: names separated by commas, for the
   [player table](seasons-and-players.md#player-table). Use the same spelling
   every week. Players who checked in with the QR code are added
   automatically.
5. **Add team** adds more rows (the form starts with eight).
6. Press **Save as draft** or **Publish results**.

Placement and league points are calculated automatically. More quiz points
rank higher; on equal points the smaller estimate deviation wins (a team with
a deviation beats one without); teams that are still equal share the
placement (1, 2, 2, 4).

The form refuses to save when a row has points but no team name, a team is
listed twice, points or the deviation are negative, or a value is not a
number. If you typed results for a day on which a planned night (or a night
opened by player check-ins) exists at the venue, the results are booked on
that night instead of creating a second one.

### Draft or published

* **Save as draft** keeps the night out of every public table, the public
  API and the embed. Only people who may edit the night see it, with a
  preview of its night page. Use it to finish typing later or to
  double-check.
* **Publish results** makes the night count: league table, player table,
  night page, share images, API, embed and TV page. Publishing also sends the
  results to the pub's [outbound webhooks](../integrations/outbound-webhooks.md)
  and, if the server runs the [night mail](../deployment/night-mail.md),
  players who checked in and opted in get a mail the next morning.

Saving a published night as a draft takes it out of the tables again.

### Score sheet mode (points per round)

If the league has **Rounds on the score sheet** set (an admin setting, e.g.
`6`), the form looks like the paper score sheet: one column per round
(R1 … R6), the **Total** and **Estimate ±**. Type the round points; the total
fills itself in. If a typed total does not match the rounds, the form refuses
to save, so typos on the sheet are caught. Leave the total empty to let the
rounds decide. The round points are stored per team and shown on the night
page and team pages.

A night that was saved with round points keeps its layout even if the league
setting changes later.

### Photograph the score sheet

When the server operator has configured a Claude API key, the form shows a
**Photograph the score sheet** box above the table. On a phone the button
opens the camera: take one photo of the whole filled-in sheet and tap
**Read photo**.

* The photo is read by Claude (Anthropic's AI model): team names in the order
  written, one score per round, the total and, if present, the estimate
  deviation.
* The result only **prefills the form**. Nothing is saved or published: check
  every row against the paper sheet and then press **Save as draft** or
  **Publish results**. The rows read from the photo replace the rows that
  were in the form.
* Fields with a **yellow frame** need a look: hard to read, implausible
  (left empty, never guessed), a round missing, or rounds that do not add up
  to the written total. The frame disappears once you change the field. A
  total that does not match is kept on purpose, so the sum check refuses to
  save until you fix it.
* Names are matched to the league's teams like typed names (see
  [Same team, different spelling](#same-team-different-spelling)). Unknown
  names are marked **new team**.
* If reading fails (blurry photo, timeout, no key) you get a short message
  and can type the results as usual.

Photos may be JPEG, PNG, WebP (HEIC if the server supports it), at most
10 MB. **The photo is sent to Anthropic to be read and is not stored by
LeagueLedger.** Before sending it is rotated upright, scaled down and
re-encoded without location or device data. Each user can have at most 10
photos read per hour. The photo box is not available in a paused league.

Server operators configure the feature with `ANTHROPIC_API_KEY`,
`SCORE_SHEET_MODEL` and `SCORE_SHEET_EFFORT`; see
[Configuration](../getting-started/configuration.md).

### Same team, different spelling

On paper teams write their name differently from night to night. LeagueLedger
helps in three ways:

* **Trivial differences never create a new team.** Case, umlauts
  (`Bärs` = `Baers`), accents, punctuation and a leading *The/Die/Der/Das/Team*
  are ignored when matching a typed name, and so are spellings remembered
  from earlier merges.
* **Look-alike names ask first.** If a new name looks like an existing team
  (e.g. *Quizly Bears* vs. *Quizzly Bears*), the form shows "Is this a team you
  already know?". Correct the name to book the existing team, or tick
  **Yes, these are new teams** and save again.
* **Merge duplicates.** With the *may merge teams* right, **Teams &
  duplicates** (`/quizmaster/teams`) lists likely duplicates and merges two
  teams: results, players, QR points and members move to the team that stays,
  and the old spelling is remembered for next time. Two teams that both have a
  result on the same night cannot be merged; fix that night first. A merge
  cannot be undone. Details:
  [Team Management](../administration/team-management.md#merging-duplicate-teams).

## Correcting a night

**Edit** on the quizmaster page opens the same form for an existing night.
Who may correct a night:

* the quizmaster who entered it;
* quizmasters with the **may correct every night** right for the venue;
* the venue's publicans and admins.

You cannot move a night into a league or venue you have no rights for.
Every save is logged with user and time under **Changes** at the bottom of
the edit page (created, draft, updated, published, unpublished).

Nights delivered automatically by Quizarium (see
[Quiz Results Webhook](../integrations/quiz-results-webhook.md)) cannot be
edited here; they are corrected by a new delivery from Quizarium.

## After the night

### Night page and WhatsApp text

Every published night has its own page at `/leaderboard/nights/<id>` (linked
as **Night page** on the quizmaster page and from the league table). It shows
the placements, the points per round, the estimate deviation, the league
points and how each team moved in the season table.

Under **Share the result** there is a ready-made text for the pub's WhatsApp
group: date, quizmaster, the top three and the link to the page. **Copy
text** puts it on the clipboard, **Open in WhatsApp** opens it in WhatsApp.
The page also offers the [winners image](share-images.md) for Instagram and
co. Drafts have no public page.

For nights delivered by Quizarium, players who checked in can look up the
questions and answers for 14 days (see
[Night Answers from Quizarium](../integrations/night-answers.md)).

### CSV downloads

* **CSV** next to a night: the night's results.
* **CSV: League table / Player table** under *More* on the league card: the season
  tables, the same as on the public league page. Add `?season=<id>` for an
  earlier season.

The files open directly in German-language Excel (UTF-8, `;` as separator,
decimal comma). Quizmasters download nights of their own venue and the tables
of their own leagues.

### Certificates

**Certificates** (`/quizmaster/certificates?league_id=<id>`) offers printable
PDF certificates (A4 landscape, in the pub's colours and logo):

* **Halfway champion**: the leader of the halfway table, once the halfway
  date has passed;
* **Season: places 1 to 3**: final once the season has ended; while it is
  running a preview marked *Provisional*.

Teams that share a place each get a certificate. Download all as one PDF or
one per team. Certificates need a season (see
[Seasons & Player Table](seasons-and-players.md#seasons)).

### Social media and pub TV

* **Social media posts** opens the pub's social kit: a caption and images for
  the winners of the latest night and an announcement for the next planned
  night, in German or English. See
  [Pub Showcase, Social Posts & Own Domains](../integrations/pub-showcase.md).
* **Open on the pub TV** shows the league table full screen. Leave it open on
  the TV: it updates itself when results are published.

## League scoring

Every quiz night awards **league points by placement**; the quiz points only
break ties (like goal difference in football).

| Placement | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 and below |
|---|---|---|---|---|---|---|---|---|
| League points (default) | 10 | 8 | 6 | 5 | 4 | 3 | 2 | 1 |

* Equal placements share the league points of that place (1, 2, 2, 4).
* The table is ordered by league points, then total quiz points, then wins.
* QR-code points are shown separately and only change the order if the
  league uses *QR points as tiebreaker* (then they count after quiz points).
* The points per place, the tie rule and the rounds on the score sheet are
  set per league by an admin (see
  [League Management](../administration/league-management.md)); publicans can
  choose the points in the setup wizard before the first night.

Results from every quizmaster of a league (typed or delivered by Quizarium)
count in the same league table. If a league spans several venues, the
leaderboard offers a venue filter.

## Related pages

- [Publican Guide](publican.md)
- [Seasons & Player Table](seasons-and-players.md)
- [Winners Image](share-images.md)
- [Event Management](../administration/event-management.md)
