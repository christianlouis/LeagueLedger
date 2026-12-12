# League Management

Admins manage leagues at **Admin → Manage Leagues** (`/admin/leagues`).
A league groups teams, quiz nights, seasons, QR sets and QR codes, typically
one per venue or quiz series. Its scoring rules (points per place, tie rule,
ranks, guest list) apply to every table of the league.

## Permissions

All pages and actions on this page require admin rights (`is_admin`).
Visitors are sent to the login, other signed-in users get `403 Forbidden`.
Pub publicans can create their pub's first league, set its points scheme
before the first published night and add a season in the
[setup wizard](../user-guide/publican.md#setting-up-a-new-pub); everything
else here is admin-only. See
[Roles and Permissions](roles-and-permissions.md).

## The league list

`/admin/leagues` lists all leagues with their team, quiz night and QR-set
counts. Filter by *All*, *Active* or *Archived*. Each row links to the
league's edit page, its TV view (`/leagues/<slug>/tv`) and its certificates
page. *New League* opens an empty form.

## Actions

| Action | How | Notes |
| --- | --- | --- |
| Create | *New League* | New leagues are always active. All fields below can be set right away. |
| Edit | Click a league | All fields below, plus seasons and invitations. |
| Archive | *Archive league* | Sets the league inactive. It disappears from league selection; teams, nights and results are kept. Quizmaster and publican rights in an archived league no longer count. |
| Restore | *Restore league* | Makes an archived league active again. |
| Delete | *Delete league* | Only for leagues **without** teams, quiz nights, QR sets or QR codes (e.g. created by mistake). Its seasons, share-image looks and scoring history go with it. Leagues in use must be archived instead. |

## League fields

| Field | Rules | Effect |
| --- | --- | --- |
| **Name** | Required, 2–100 characters, unique (case-insensitive). | Shown everywhere. |
| **Slug** | Lower-case letters, digits and single hyphens, at most 120 characters, unique. Empty = derived from the name. | Public URLs such as `/leagues/<slug>`. |
| **Publisher** | Optional, at most 100 characters. | Who runs the league, e.g. the venue or quizmaster. |
| **Description** | Optional, at most 2000 characters. | Shown on the league page. |
| **Rounds on the score sheet** | Whole number 0–12. Empty or 0 = off. | With e.g. 6 the results form asks for points per round, like the paper sheet, and team pages show round columns and the best round. Without it only a total per team is entered. |
| **League points per place** | See below. | Turns each night's placement into league points. |
| **Tie rule** | One of two options. | Decides equal league points in the table. |
| **Guest list** | Whole number 0–20. Empty, 0 or 1 = off. | With e.g. 3, teams with fewer than 3 nights and no win are listed below the table as guests, without a place. The count uses the team's whole history in the league. |
| **Ranks** | See below. | Named levels teams climb with their all-time league points. |

### League points per place

The form shows one row per place, with *and below* on the last one. Rules:

- whole numbers, none negative,
- a lower place never gets more than the place above,
- at most 50 places.

The last value applies to every lower place. Left at the default, the league
uses `10, 8, 6, 5, 4, 3, 2, 1`. A scheme such as `3, 2, 1, 0` gives nothing
below third place.

On a night, LeagueLedger places teams by quiz points; equal quiz points are
decided by the estimate question (smaller deviation wins). Teams still equal
share the place and both get the points of that place; the next place is
skipped (1, 2, 2, 4).

### Tie rule

Equal league points in the table are decided by

- **quiz points, then wins** (default), or
- **quiz points, then QR-code points, then wins** (`qr_points_tiebreaker`).

QR-code points come from redeemed point codes. With the default rule they
are shown in the table but never change the order.

### Changing the scoring of a league that has played

League points are not stored per night; they are recalculated from the
placements whenever a table is shown. A new points scheme or tie rule
therefore changes all nights already played, including earlier seasons and
all-time ranks. Quiz points and placements stay as they are.

If the league has published nights with results, saving a changed scheme or
tie rule asks for confirmation (*Understood: the tables change
retroactively*). Every change is recorded with old value, new value, user and
number of affected nights, and the last ten appear under **Scoring changes**
on the edit page. It is also written to the audit log.

### Ranks

One rank per line as `points: name`, lowest first, e.g.

```text
0: Rookies
10: Contenders
30: Regulars
```

Up to 12 ranks, names up to 40 characters, the lowest must start at 0 and no
two ranks may share a threshold. Leave the field empty for the default ranks
(shown greyed out in the field), which scale with the points for first place.
See [Points & Achievements](../user-guide/points-and-achievements.md#ranks).

## Seasons

A season is a date window for the tables, edited in the **Seasons** section
of the league's edit page:

| Field | Rules |
| --- | --- |
| Name | At least 2 characters, unique within the league. |
| Start, End | Both required; the end not before the start; at most three years long. |
| Halfway | Optional, must lie within the season. Empty = end of the month around the midpoint (30 June for a calendar year). |

Each season row links to its table, its halfway table and a print view of the
halfway table. Without any season the tables show all time. Deleting a season
only removes the date window; nights and results are kept. The current
season is the one that contains today, otherwise the latest one that has
started. More in
[Seasons & Player Table](../user-guide/seasons-and-players.md).

## Invitations

The invitation section on the edit page (**Invite by e-mail**, **Invite by
link**, **Open invitations**) invites people to work in this
league:

- a **quizmaster** for every venue of the league (venue left empty) or for
  one venue,
- a **publican** of one venue.

Invite by e-mail, or create a link to send yourself (e.g. via WhatsApp). For
quizmasters, two switches can be set: *may correct all nights at this venue*
and *may merge duplicate teams*. A link works once, for 14 days. Open
invitations are listed with *Resend* (e-mail) or *New link*, and *Revoke*.
Limits: the same address cannot be mailed again within 10 minutes, and one
person sends at most 50 invitation mails per day. Publicans of a pub are
invited from the pub's admin page instead. See
[User Management](user-management.md) and
[Publican Guide](../user-guide/publican.md#invitations).

## Leagues of a pub or a group

A league can belong to a **pub** (its house league) or to a **pub group**
(a group league that only carries the seasons of the group table). Both links
are managed on the pub and group admin pages, not here; see
[Pubs & Pub Groups](pubs.md). A pub's league uses the pub's name as venue
for every planned night, its pub publicans get publican rights in it, and it
is paused when the pub's subscription ends. Group leagues do not appear in
the quizmaster area.

## On other websites

The edit page shows the league's public JSON standings
(`/api/public/leagues/<slug>/standings`) and the WordPress shortcode for the
LeagueLedger plugin. See
[Website Embed, JSON & WordPress](../integrations/embed-and-wordpress.md).

## The default league

The league with slug `default` holds data that has no explicit league and is
the fallback for league selection. It can be renamed, but its slug cannot be
changed and it cannot be archived or deleted.

## Security

Every state-changing action is a `POST` form with a per-session CSRF token.
Requests without a valid token are rejected with `403`. Creates, updates,
archive, restore, deletes and season changes are written to the audit log.
