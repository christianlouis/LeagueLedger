# League Management

Admins manage leagues at **Admin Panel → Manage Leagues** (`/admin/leagues`).
A league groups teams, events, QR sets and QR codes, typically one per venue or
quiz series (for example a weekly quiz at the Irish Rover). LeagueLedger does
not need any external quiz software to run a league.

## Permissions

All league pages and actions require an account with **admin** rights
(`is_admin`). Other signed-in users and visitors get `403 Forbidden`.
Quizmasters and publicans work inside their league, venue or pub from the
quizmaster area; see [Roles and Permissions](roles-and-permissions.md).

## Actions

| Action | How | Notes |
| --- | --- | --- |
| List | `/admin/leagues` | Filter by *All*, *Active* or *Archived*. Shows team, event and QR-set counts per league. |
| Create | *New League* | New leagues are always active. |
| Edit | Click a league | Name, slug, publisher and description. |
| Archive | *Archive* button | Sets the league inactive. It disappears from league selection; teams, events and results are kept. |
| Restore | *Restore* button | Makes an archived league active again. |
| Delete | *Delete* button | Only for leagues **without** teams, events, QR sets or QR codes (e.g. created by mistake). Leagues in use must be archived instead. |

## Validation

- **Name**: required, 2–100 characters, unique (case-insensitive).
- **Slug**: lower-case letters, digits and single hyphens, at most 120
  characters, unique. Left empty, it is derived from the name.
- **Publisher**: optional, at most 100 characters.
- **Description**: optional, at most 2000 characters.

## The default league

The league with slug `default` holds data that has no explicit league and is
the fallback for league selection. It can be renamed, but its slug cannot be
changed and it cannot be archived or deleted.

## Security

Every state-changing action is a `POST` form carrying a per-session CSRF token
(`admin_csrf_token` in the session). Requests without a valid token are
rejected with `403`. The helpers `get_csrf_token` / `verify_csrf_token` in
`app/views/admin_leagues.py` are meant as the pattern for the remaining admin
forms.
