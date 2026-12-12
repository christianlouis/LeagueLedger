# Pubs & Pub Groups

A **pub** is a venue with its own publicans, public showcase page, table
booking and (optionally) KaufDeinQuiz subscription. Each pub runs its own
league, the **house league**. Leagues without a pub still work; they use free
venue names and venue publicans instead.

All pages here are admin-only (`users.is_admin`). Publicans manage their own
pub from the quizmaster area; see the [Publican Guide](../user-guide/publican.md).

## The pub list

**Pubs** in the user menu (`/admin/pubs`) lists every pub with city,
leagues, publicans and status, plus a link to its setup wizard. **New pub**
opens an empty form. Alternatively, create a pub in the setup wizard
(`/quizmaster/setup`), which then guides you or the publican through league,
colours, season, quizmasters, poster and a trial night.

## Pub fields

| Field | Rules | Effect |
| --- | --- | --- |
| **Name** | At least 2 characters, unique (case-insensitive). | The venue name of the pub's quiz nights. Publican rights, colours and logo, posters and the showcase match nights by this name. It cannot be changed while leagues are linked to the pub: unlink them first. |
| **Slug** | Lower-case letters, digits and hyphens; unique. | Public address `/pubs/<slug>`; also the slug of a house league created from here. |
| **City**, **Website** | Optional. The website must start with `https://` or `http://`. | Shown on the showcase. |
| **Active** | Checkbox. | Inactive pubs have no showcase (`404`), and their pub publicans lose their rights until the pub is active again. |

Showcase texts, news, social links and booking settings are edited with
**Edit showcase**, which opens the same editor publicans use
(`/quizmaster/pubs/<id>/edit`).

## Publicans

Add a **pub publican** with the username or e-mail of an active account, or
invite someone without an account by e-mail or link from the same page.
Remove a publican with **Remove**. Pub publicans get publican rights for the
pub's nights in every league linked to the pub: they correct every night,
manage quizmasters, merge teams, set the look, edit the showcase, manage
bookings and webhooks, and run the setup wizard for the pub. See
[Roles and Permissions](roles-and-permissions.md).

## Leagues of a pub

| Action | Effect |
| --- | --- |
| **Create league "&lt;pub&gt;"** | Creates the house league with the pub's name and slug. Refused if a league with that name or slug exists; link that one instead. Add a season on the league page afterwards. |
| **Link existing league** | Links a league that belongs to no pub or group. Its nights should use the pub's name as venue; fix older venue names with **Rename venue** in the season plan. |
| **Unlink** | The league no longer belongs to the pub. Pub publicans lose their rights in it. |

Once a league belongs to a pub, new nights in its season plan always use the
pub's name as venue.

## KaufDeinQuiz subscription

A subscription bought in the KaufDeinQuiz shop creates or updates the pub
automatically (see [Pub Subscription Unlock](../integrations/entitlements.md)).
The **KaufDeinQuiz subscription** box on the pub page shows its status and the
time of the last update from the shop. Use it to

* link the pub to a subscription by entering its **Subscription reference**
  (8 to 64 letters, digits, `-`, `_`, `.`, `:`), for example after the shop
  reported the pub's name as taken;
* set the status to **Active** or **Paused** by hand;
* remove the link by saving an empty reference; the pub is then no longer
  paused by a subscription.

Every change made in this box (link, status, removal) is written to the
[audit log](admin-panel.md#audit-log).

While a pub is **paused**, its house leagues keep all nights, tables and
pages, but no new nights can be planned, entered or created by check-ins,
and no trial night can be started.

## Pub groups

Pub groups are networks of pubs with a joint **group table**. They are only
available when the server sets `PUB_GROUPS_ENABLED`; otherwise
`/admin/pub-groups` and the public group table answer `404`.

On **Pub groups** (`/admin/pub-groups`):

| Field / action | Effect |
| --- | --- |
| **Name**, **Slug**, **Description** | The slug is the public address `/leaderboard/groups/<slug>`. |
| **Active (group table is public)** | Without it the group table answers `404`. |
| **Exchange points** | Teams with the same name at several member pubs count as one team in the group table. Without it each pub's teams stay separate rows. |
| **Member pubs** | Add or remove pubs. |
| **Create group league** | Optional. A league (slug `group-<slug>`) that only carries the seasons of the group table; it has no nights of its own. Add its seasons on the league page. Without a group league the group table runs per calendar year. |

The group table adds up the league points each team earned in the member
pubs' leagues, ordered by league points, quiz points, then wins.

## Audit

Creating and changing pubs, publicans, league links, groups and group
members is written to the [audit log](admin-panel.md#audit-log). Changes in
the subscription box are currently not logged.

## Related pages

- [Publican Guide](../user-guide/publican.md)
- [League Management](league-management.md)
- [Pub Showcase, Social Posts & Own Domains](../integrations/pub-showcase.md)
- [Table Booking](../integrations/table-booking.md)
