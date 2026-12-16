# Team card on answer sheets (check-in by sheet code)

Quizarium prints answer sheets where every team has a short **sheet code**
(e.g. `PZX`) and a symbol instead of a team number. With the league switched
on, every team also gets a **team card**: an extra sheet in its stack that the
team keeps and takes home. It carries

- the team's code and symbol,
- **one check-in QR code per team** (everyone in the team scans once),
- the next quiz nights at the pub with the **planned quizmaster** and a QR code
  to all dates and the league table.

## Player side

The QR code opens `/checkin/<league>/team?venue=…&night=YYYY-MM-DD&sig=…&code=PZX`.

- No account needed: the player types a name (and optionally the team name as a
  hint for the quizmaster). Logged-in players check in with their account.
- A name-only check-in made in a browser that then logs in is taken over by the
  account, so nobody shows up twice.
- The link works from the quiz day until **7 days after** it (the card goes home
  with the team). Before: "opens on the quiz day"; after: 410 "expired".
- The signature covers league, venue and night, not the code. A made-up code is
  harmless: no team is ever booked with it.

Check-ins are stored in `sheet_checkins` (night, code, name, optional account,
optional team name hint) and are **not** booked until the quizmaster books a
result with that code.

## Quizmaster side (result form)

Every result row has a field **Sheet code(s)**. The form lists who checked in
with which code tonight ("PZX · Quizzly Bears: Anna M., Ben").

- When a row has a code, everyone who checked in with that code is booked for
  that team (player table; with an account also "Was hatte ich falsch?").
  Check-ins that come in after the results were saved join the team right away.
- **Replacement set:** a team that played on two sets gets both codes in one row
  (`HTZ MGX`), or one row per code with the same team name. Rows of the same team
  are merged **round by round**; if both rows have points for the same round the
  form says so ("same round on two answer-sheet codes") and saves nothing.
  Different estimates on the two rows are refused as well.
- One code on two different teams is refused.
- The codes are stored on the result (`event_results.sheet_codes`) and shown
  again when the night is edited.

## Team card data for the generator: `POST /api/v1/team-card`

Signed exactly like the [result webhook](quiz-results-webhook.md) (same secret
`LEAGUELEDGER_RESULTS_WEBHOOK_SECRET`, headers `X-LeagueLedger-Timestamp` and
`X-LeagueLedger-Signature` over `<timestamp>.<body>`). Read-only.

Request body:

```json
{"league": "irish-rover", "venue": "Irish Rover", "date": "2027-01-07", "nights": 5}
```

Response (`200`):

```json
{
  "status": "ok",
  "league": {"slug": "irish-rover", "name": "Irish Rover Quiz League"},
  "venue": "Irish Rover",
  "date": "2027-01-07",
  "checkin_url": "https://app.leagueledger.net/checkin/irish-rover/team?venue=Irish+Rover&night=2027-01-07&sig=…&code=",
  "valid_until": "2027-01-14",
  "league_url": "https://app.leagueledger.net/leagues/irish-rover",
  "calendar_url": "https://app.leagueledger.net/leagues/irish-rover/calendar.ics",
  "schedule": [
    {"date": "2027-01-14", "time": "19:00", "quizmaster": "Quiztian"},
    {"date": "2027-01-21", "time": "19:00", "quizmaster": null}
  ]
}
```

- `checkin_url` ends in `code=`: the generator appends each team's code.
- `schedule` lists the next planned nights **after** `date` at the same venue
  (season plan, `/quizmaster/schedule`), at most `nights` (1–10, default 5).
  `quizmaster` is the planned quizmaster of the night, `null` when nobody is
  planned yet (the card then says "wird noch bekannt gegeben").
- Errors: `401` bad signature, `409` the league plays in seasons and none covers the date (no card is printed), `422` unknown league or invalid body, `503`
  webhook secret not configured.
