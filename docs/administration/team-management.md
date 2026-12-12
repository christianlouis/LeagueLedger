# Team Management

Teams belong to exactly one league (`teams.league_id`); a team name is unique
per league (case-insensitive). Most teams are not created by an admin at all:

- a **quizmaster types a new name** on the results form, or a score sheet
  photo brings one in;
- a **player registers a team** at the table while checking in or redeeming a
  QR code / winner card;
- a **signed-in user creates a team** on the teams page (`/teams/`).

This page covers what admins, publicans and quizmasters do with those teams.
For the player's view see [Teams](../user-guide/teams.md).

## Roles inside a team

| Field | Meaning |
| --- | --- |
| `teams.owner_id` | The owner. Cannot leave the team. |
| `team_membership.is_admin` | Team admin: may rename the team on the team page. The team page has no form for description, logo or open/closed; an admin sets those in the generic admin. |
| `team_membership.is_captain` | Captain: receives join requests by e-mail and may approve or deny them. |
| `teams.is_open` | Open teams can be joined directly; closed teams need an approved join request. |
| `teams.is_public` | Stored flag, set automatically when a team is registered at the table. It currently has no visible effect; joining is controlled by `is_open`. Note: the checkbox "Anyone can join the team (no invitation needed)" next to the team name on the team page sets this flag, not `is_open`, so it does not open the team. |

Whoever creates a team becomes its owner, team admin and captain.

## Unclaimed teams and claiming

A team created from a score sheet has no members. Such a team is
**claimable**: the first signed-in player who picks it on the check-in page
(`/checkin/…`) or on a QR code page (`/redeem/…`) becomes its owner (if it has
none), team admin and captain, and the team becomes public. Two players
claiming at the same moment are serialised with a row lock, so a team never
gets two "first" captains.

After that the team is registered. Other players then join it

- directly, if the team is open,
- with a join request to the captain(s), if it is closed,
- or with a winner card the team registered (see
  [QR Code Management](qr-code-management.md#winner-cards)).

Typing a new team name at the table first looks for the same name in the
league, including spellings stored as aliases by a merge, so "die quizbären"
finds the existing team instead of creating a second one.

## Merging duplicate teams

On paper the same team writes its name differently from night to night.
Duplicates are merged on **Teams & duplicates** (`/quizmaster/teams`, linked
from the quizmaster page). Allowed for admins, the league's publicans and
quizmasters whose grant has the **may merge teams** switch.

The page lists likely duplicates (names that look alike after ignoring case,
umlauts, accents, punctuation and a leading *The/Die/Der/Das/Team*). Pick the
team that disappears and the team that stays, then merge. The merge
(`app/team_merge.py`):

- moves results, players of each night, QR redemptions, achievements and
  winner cards to the team that stays;
- moves members over without their captain status (people in both teams keep
  their existing membership), deletes the merged team's join requests;
- gives the remaining team the merged team's owner if it had none;
- stores the old name as an **alias**, so typing that spelling again on a
  results form or at the table books the remaining team;
- deletes the merged team and writes a `merge` entry to the audit log.

A QR code counts once per team: if both teams redeemed the same code, the
duplicate redemption is detached from the team but kept for the audit trail.

The merge is refused when

| Message | Reason |
| --- | --- |
| Pick two different teams. | Source and target are the same. |
| Only teams of the same league can be merged. | Different leagues. |
| Both teams have a result on the same quiz night (…). | Fix that night first: one of the two results would have to be thrown away. |
| The teams changed while merging. | Someone booked a result at the same moment; reload and try again. |

A merge cannot be undone from the UI.

## Editing teams as admin

Admins change any team in the generic admin area:

| Task | Where |
| --- | --- |
| Rename, change description, open/public, deactivate | **Teams** (`/admin/team/<id>`). `is_active` off hides the team from the "unclaimed teams" choices. |
| Change the owner | `owner_id` on the team. Also make the new owner a captain/team admin in **Team Memberships**, otherwise they cannot manage the team. |
| Add or remove members, make someone captain or team admin | **Team Memberships** (`/admin/team_membership`). |
| Look at or clean up join requests | **Team Join Requests** (`/admin/team_join_request`). |
| Achievements | **Team Achievements** (`/admin/team_achievement`). |

The same warning as for users applies: the generic edit form cannot switch a
ticked checkbox off (see [User Management](user-management.md#the-user-list)).

### Deleting a team

Prefer a merge for duplicates. Deleting a team in `/admin/team` removes its
memberships, join requests, achievements and the player rows of every night,
detaches QR redemptions (the audit rows stay, the points no longer count for
any team) and unbinds winner cards the team registered (the next scan binds
them again). Results the team scored (`event_results`) are not cleaned up by
the delete: on MySQL or PostgreSQL the delete fails while the team has
results, so merge such a team instead.

## Related pages

- [Teams](../user-guide/teams.md)
- [Quizmaster Guide](../user-guide/quizmaster.md#same-team-different-spelling)
- [Seasons & Player Table](../user-guide/seasons-and-players.md)
- [Roles and Permissions](roles-and-permissions.md)
