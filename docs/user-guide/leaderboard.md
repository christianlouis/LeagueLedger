# Leaderboard

Everything on this page is public and read-only: visitors need no account.
Only **published** quiz nights count; drafts are visible only to the people who
may edit them. How the points are calculated is explained in
[Points & Achievements](points-and-achievements.md).

## League page

Each league has one shareable address, `/leagues/<slug>` (e.g.
`/leagues/irish-rover`), in the colours and with the logo of the league's pub.
It shows:

- the **season table** of the current season (choose another season with
  `?season=<id>`),
- the **halfway table**, once the season's halfway date has passed (until the
  season ends),
- the **player table**, top 30 (see
  [Seasons & Player Table](seasons-and-players.md)),
- the latest five quiz nights with their winners,
- the next five planned dates (see [Quiz nights & schedule](events.md)),
- all named ranks and the points they need,
- the guest list below the table, if the league uses one.

The team page links here with *All ranks and their points*. Quizmasters,
publicans of the league and admins also see CSV download links (see below).

## Leaderboard page

`/leaderboard/` is the interactive table with filters:

| Filter | Values |
|---|---|
| League | every active league (`league_id`) |
| Period | a season, *All time*, *This month*, *This week* (`season`) |
| Stage | *Whole season* or *Halfway standings* (`stage=full` / `halfway`) |
| Venue | one venue of a multi-venue league (`venue`) |
| View | *Teams* or *Players* (`view=teams` / `players`) |

Without a season the period falls back to all time. The page shows the top
three as a podium, the points scheme in use, the latest nights, and links to a
**Print view** (opens the print dialog, e.g. for the halfway announcement) and
to the same table as **JSON**. A bare `/leaderboard/?league_id=<id>` redirects
to the league page.

If the operator enabled pub groups, a group's joint table is at
`/leaderboard/groups/<slug>`.

## Quiz night page

Every night has its own page, `/leaderboard/nights/<id>`:

- placement, team, quiz points, round points (R1 … Rn), estimate deviation and
  league points per team;
- per round, how each team did compared to the average;
- each team's position in the season table after this night, with arrows for
  the change (*new* for teams entering the table);
- a ready-made result text to copy or open in WhatsApp;
- the **winners image** for social media, see [Winners Image](share-images.md);
- for nights whose questions come from Quizarium (if your operator switched
  this on), **Questions and answers**: players who were on that night's
  player list with their own account (check-in, QR code or winner card) can
  open them for 14 days after the night. Everyone else sees a hint instead.
  Details for operators: [Night Answers](../integrations/night-answers.md).

## Pub TV

`/leagues/<slug>/tv` is made for the screen in the pub: a full-screen 16:9
page without navigation that rotates between

1. the season table (top 10),
2. the latest quiz night (top 10),
3. the next three dates,
4. a QR code to the league page.

Each slide stays 20 seconds; change it with `?interval=<seconds>` (8–120).
The page checks for changes in the background and reloads itself when a new
result is published, so it can run unattended all evening. It shows team
names and points only, never players, and asks search engines not to index it.
The quizmaster page has a **Pub TV** button on every league card; the league
admin page has an **Open on the pub TV** link.

## CSV exports

These downloads are for the people who run the league, not for players.

| File | Address | Who may download |
|---|---|---|
| One quiz night | `/leaderboard/nights/<id>/export.csv` | admins, quizmasters and the publican of the night's venue |
| League table | `/leagues/<slug>/export/table.csv?season=<id or all>` | admins, quizmasters and publicans of the league |
| Player table | `/leagues/<slug>/export/players.csv?season=<id or all>` | as above |

The night file has place, team, one column per round, estimate deviation,
total and league points. The league table adds nights and wins (guests are
marked); the player table lists players exactly as on the public page, with
hidden players left out.

The files are made for spreadsheet programs with German settings: UTF-8 with
BOM, `;` as separator and a decimal comma. Cells that a spreadsheet would read
as a formula are prefixed with `'`, because team names are typed by anyone.

## On other websites

- **iframe widget** `/embed/leagues/<slug>` with the same filters, ready for
  any website, plus a WordPress plugin: see
  [Website Embed, JSON & WordPress](../integrations/embed-and-wordpress.md).
- **JSON**: `/api/public/leagues/<slug>/standings`, and the richer
  [Public API v1](../integrations/public-api.md).
- **Pub pages** with the next quiz and the table: see
  [Pub Showcase](../integrations/pub-showcase.md).
