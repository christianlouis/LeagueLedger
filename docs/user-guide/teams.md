# Teams

A team belongs to exactly one league. Its name is unique in that league
(case is ignored). The team collects league points from the quiz nights it
plays; its members are the players who registered with it.

Admins, quizmasters and publicans: see
[Team Management](../administration/team-management.md).

## How teams come into being

There are three ways, and most teams use the first two:

1. **The quizmaster types the name** on the results form or a score sheet
   photo brings it in. Such a team has no members yet.
2. **A player registers it at the table**: on the check-in page or on the
   page of a QR code or winner card, pick *register a new team* and type the
   name.
3. **On the teams page** (**Teams**, `/teams/`): choose the league, type a
   name under *Create New Team* and press *Create Team*.

Whoever creates a team in step 2 or 3 becomes its owner, team admin and
captain. Typing a name that already exists in the league (also with a
different spelling the league has stored as an alias after a merge) picks
the existing team instead of creating a second one.

## Claiming a team

A team that has no members yet (typically one the quizmaster created from
the score sheet) is **unclaimed**. On the check-in page and on QR code pages
such teams are offered next to your own. The first signed-in player who picks
one becomes its owner, team admin and captain. If two players at the same
table try at the same moment, only one becomes captain; the other is treated
like any later player.

## Joining a team

A registered team is either **closed** (the default) or **open**:

- **Open team**: *Join team* on the team page or *Join Team* on the teams
  list makes you a member at once. At the table, typing the open team's name
  on the check-in or QR code page also makes you a member.
- **Closed team**: *Request to join* opens a form with an optional message.
  The team's captains get an e-mail (and a push notification, if they turned
  that on) with an approve and a deny link. You get an e-mail with the
  answer. While a request is pending you cannot send another one for the
  same team.

Teams created on the teams page or at the table start closed. Only an admin
can make a team open.

A third way in is the team's **winner card**: once your team has registered
a winner card, everyone else at the table scans the same card and joins the
team (see [QR Codes](qr-codes.md#winner-cards)).

## Roles inside a team

| Role | Can do |
| --- | --- |
| **Owner** | Everything a team admin can. The owner cannot leave the team. |
| **Team admin** | Rename the team on its page. Shown as *Captain* in the member list. |
| **Captain** | Receives join requests and approves or denies them. |
| **Member** | Appears in the member list, may leave the team. |

The team creator holds all of these at once. Making someone else captain or
team admin, or changing the owner, is done by an admin
([Team Management](../administration/team-management.md#editing-teams-as-admin)).

### Managing the team

Team admins see a **Team management** box at the bottom of the team page
with the team name field and *Save*. The box also has a privacy checkbox; it
stores the team's public flag but does not change who can join. Whether the
team is open or closed is set by an admin, as described above.

### Approving join requests

Open the approve or deny link from the e-mail while logged in as a captain,
team admin or owner of that team. Approving adds the player as an ordinary
member. Each link works once.

## The team page

Every team has a public page (`/teams/<id>`) with:

- the league, the current season, the team's place and league points,
- its **rank** (Rookies, Contenders, …) and the points to the next one,
- season summary, last quiz night, best round and all nights (wins, average),
- the team's QR-code points, if it has any,
- **badges** earned on quiz nights,
- the members,
- a table of every quiz night with place, round scores, quiz points,
  league points and the players of that night,
- a *Share team* button (WhatsApp).

Members may also add a **team pass** to Apple Wallet or Google Wallet if the
operator has set this up; see
[Wallet Passes](../integrations/wallet-passes.md).

Points, ranks and badges are explained in
[Points & Achievements](points-and-achievements.md).

## Leaving a team

Members find *Leave team* at the bottom of the team page. The owner cannot
leave. Results the team already scored stay with the team.

There is no button to delete a team or to merge two teams. Duplicates (the
same team spelled differently on different nights) are merged by an admin,
a publican or a quizmaster with that right; the old spelling is kept as an
alias, so it books the right team next time.

## Troubleshooting

| Problem | What to do |
| --- | --- |
| "Team name already exists" | The name is taken in this league. Join that team instead, or pick another name. |
| "Team … is already registered" at the table | The team has members and is closed. Send a join request from the team page, or ask a member for the team's winner card. |
| Your team appears twice in the table | Tell your quizmaster; they or the publican can merge the two teams. |
| No league points | League points come from published quiz nights only. Check the night page or ask the quizmaster whether the results are published. |
