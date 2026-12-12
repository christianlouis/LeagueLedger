# Admin Panel

The admin area is for accounts with admin rights (`users.is_admin`). Every
admin page checks this on the server: visitors who are not logged in are sent
to the login, logged-in users without admin rights get `403 Forbidden`. How
the first admin is created and how rights are granted is described in
[User Management](user-management.md).

Admins reach the admin area from the user menu: **Admin** (`/admin`),
**Pubs** (`/admin/pubs`) and **Audit log** (`/admin/audit`).

## Dashboard (`/admin/`)

A read-only overview with links into the other sections:

| Card | Shows |
| --- | --- |
| **Users** | Total, active, verified, admins, new in the last 30 days; link *Manage Users*. |
| **Teams** | Total, active, with and without the public flag; link *Manage Teams*. |
| **Events** | Past and upcoming quiz nights (cancelled ones not counted), the next one; link *Manage Events*. |
| **System** | Whether the database answers, and the uptime of the host machine. |

Below the cards: new users per month, teams by number of members and the
next upcoming nights (with *Add Event*). The
buttons at the top lead to the **Audit log** and to **Manage All Models**.

## Generic admin (`/admin/models`)

A plain create/read/update/delete interface for the database tables below.
Each has *Manage* (paginated list, `/admin/<model>`) and *Add New*
(`/admin/<model>/new`); a record opens at `/admin/<model>/<id>`.

| Model | Path | Typical use |
| --- | --- | --- |
| Users | `user` | Activate/deactivate, verify, admin rights; see [User Management](user-management.md). |
| Leagues | `league` | Prefer [League Management](league-management.md). |
| Teams, Team Memberships, Team Join Requests, Team Achievements | `team`, `team_membership`, `team_join_request`, `team_achievement` | Owner, captains, members, open/closed; see [Team Management](team-management.md). |
| QR Codes, QR Sets, QR Redemptions (audit) | `qr_code`, `qr_set`, `qr_redemption` | Limits, expiry, deleting codes, redemption history; see [QR Code Management](qr-code-management.md). |
| Events, Event Results | `event`, `event_result` | Raw edits of quiz nights; see [Event Management](event-management.md). |
| League Quizmasters, Venue Publicans | `league_quizmaster`, `venue_publican` | Grant or revoke roles directly; see [Roles and Permissions](roles-and-permissions.md). |
| OAuth Accounts, Event Attendees, User Points | `oauth_account`, `event_attendee`, `user_points` | Older tables, rarely needed. Check-ins are stored as players of a night, not as event attendees. |

Things to know about the generic forms:

- Deleting is a `POST` with the admin CSRF token. Deleting a **team** also
  removes its memberships, join requests, achievements and player rows,
  detaches its QR redemptions and unbinds its winner cards. Deleting a
  **user** also removes their role grants. See the linked pages for details.
- Unticking a checkbox in an edit form does not switch the value off; see
  the warning in [User Management](user-management.md#the-user-list).
- Every create, update and delete is written to the audit log. Changing
  `is_admin` is logged as `elevate`/`demote`, creating or deleting a
  quizmaster or publican row as a role grant/revoke.

The same page has quick actions: **Manage Leagues**, **Pubs**, **Audit log**,
**QR Code Dashboard** (`/qr/`), **Generate QR Code (10 points)** (one
single-use code of the default league outside any set, returned as an image) and **View Teams**.

## Dedicated admin pages

These have their own forms with validation, and should be used instead of
the generic admin where they exist:

| Page | Path | Content |
| --- | --- | --- |
| Leagues | `/admin/leagues` | Leagues, scoring rules, ranks, seasons, invitations. See [League Management](league-management.md). |
| Pubs | `/admin/pubs` | Pubs (name, slug, city, website, active), their publicans, the leagues they run (link, unlink, or create a house league), and the KaufDeinQuiz subscription reference ([Entitlements](../integrations/entitlements.md)). The pub page, news, bookings and own domain are managed from the quizmaster area; see [Pub Showcase](../integrations/pub-showcase.md) and [Table Booking](../integrations/table-booking.md). |
| Pub groups | `/admin/pub-groups` | Networks of pubs with a joint group table. Only when `PUB_GROUPS_ENABLED` is set; otherwise `404`. |
| QR codes | `/qr/` | QR sets, point codes, PDFs and admin links. See [QR Code Management](qr-code-management.md). |
| Audit log | `/admin/audit` | See below. |

Quiz nights, results, the season plan and venue settings are not in the
admin area: admins use the quizmaster area (`/quizmaster/`) with rights for
every league. See [Event Management](event-management.md).

## Audit log

Every administrative action is recorded in the audit log at **/admin/audit**
(admins only; also linked in the admin menu and on the admin pages). Each entry
shows who (user id plus a snapshot of the username, kept when the account is
deleted), when (UTC), the action, the record (type, id, short label) and a
compact diff of the changed fields.

Logged actions: create/update/delete in the generic admin and in the league,
pub and pub-group admin, archive/restore of leagues, admin rights (the one-time
setup elevation and toggling `is_admin` on a user: "elevate"/"demote"),
quizmaster and publican grants and revokes (admin, publican venue page and
accepted invitations; the inviter is kept in `invited_by`), invitations
sent/resent/revoked, team merges, table bookings (admin cancel of a paid table,
paid out, refunded), a pub's own domain, QR sets and codes (also `/qr/generate`),
issued QR admin links and codes linked to a night, and venue renames. The entry
is written in the same database transaction as the action.

Secrets are never stored: fields named like a password, token, secret, key,
hash or code (QR codes and invitation links are bearer tokens) appear as `***`,
images as `<binary>`. The page filters by action, record type, user (name or
id) and date range.

**Personal data:** e-mail addresses are masked (`a***@example.de`), an
invitation is labelled `Einladung #<id>` plus the masked address. For user
accounts only `id`, `is_admin`, `is_active`, `is_verified` and `language` are
stored and the label is `User #<id>`. When an account is deleted (by the user
or by an admin), its entries show the anonymised name (`deleted_user_<id>`),
entries about the account are reduced to those fields, and role labels with
the old username show `User #<id>`.

**Retention:** entries older than 365 days are deleted by

```bash
python -m app.admin_audit prune            # default: older than 365 days
python -m app.admin_audit prune --days 180 # shorter retention
```

Production runs it as a daily Kubernetes CronJob (app image, same database
environment as the app, command `python -m app.admin_audit prune`); the
manifest lives in the cluster state repository.

## Backups

The admin area has no backup function. Back up the database as described in
[Backup & Recovery](../deployment/backup-recovery.md).

## Related pages

- [Roles and Permissions](roles-and-permissions.md)
- [User Management](user-management.md)
- [League Management](league-management.md)
- [Team Management](team-management.md)
- [QR Code Management](qr-code-management.md)
- [Event Management](event-management.md)
