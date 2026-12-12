# User Management

User accounts are managed in the generic admin area under **Users**
(`/admin/user`). Roles (quizmaster, publican) are not fields on the account,
they live in their own tables and are granted per league, venue or pub; see
[Roles and Permissions](roles-and-permissions.md).

!!! note "Admins only"
    Every page under `/admin/…` requires `users.is_admin`. Anonymous visitors
    are sent to the login, signed-in users without admin rights get `403`.

## The first admin

A fresh installation never ships default credentials. The first admin comes
from the environment (`app/db_init.py`, `bootstrap_admin`):

| Variable | Effect |
| --- | --- |
| `ADMIN_EMAIL` | Required. If an account with this address exists, it is promoted to admin; otherwise a local account is created. Without it no admin is created and a warning is logged. |
| `ADMIN_PASSWORD` | Optional, at least 12 characters. If empty, a random password is generated and written to the log **once**. |
| `ADMIN_USERNAME` | Optional. Defaults to the part of the address before `@`. |
| `ADMIN_OAUTH_PROVIDER` | Optional, e.g. `authentik`. The admin account may then sign in through that provider; admin accounts are never linked to a social login by e-mail address alone. |

Bootstrapping only runs while no admin exists. As a fallback, the page
`/setup` lets the signed-in, verified account whose e-mail equals
`ADMIN_EMAIL` promote itself once; after that the setup is marked as
completed and the page refuses.

## The user list

`/admin/user` lists all accounts with paging (`?page=` and `?per_page=`,
5–100 rows). There is no search box; for a quick overview the admin
dashboard (`/admin/`) shows totals for active, verified and admin accounts
and new registrations in the last 30 days.

Click the edit icon to open an account (`/admin/user/<id>`). The form shows
every column of the `users` table. The fields that matter in practice:

| Field | Meaning |
| --- | --- |
| `is_active` | Off = deactivated. The account can no longer log in, and sessions that are still open on other devices are cleared on their next request. |
| `is_verified` | E-mail confirmed. Local accounts must be verified before they can log in; accounts from a social login are not checked. |
| `is_admin` | Admin rights. Changing it is logged as `elevate` / `demote` in the audit log. |
| `display_name` | Public name in tables instead of the username (users set it themselves on their profile). |
| `language` | `de`, `en` or empty (follow the browser). |

!!! warning "Unticking a box in the edit form"
    The generic form only sends checkboxes that are ticked, and the update
    only changes fields that were sent. Unticking `is_active`, `is_admin` or
    `is_verified` in the browser form therefore does **not** switch the value
    off. Until the form is fixed, switch such a flag off with a request that
    sends the value explicitly (for example `is_admin=false`) or directly in
    the database, and check the result in the user list and the audit log.

Do not edit `hashed_password`, `verification_token` or `reset_token` by hand.
There is no "reset password" button for admins: users reset their password
themselves through **Forgot password** on the login page
(`/auth/forgot-password`), which mails them a link.

## Granting roles

| Role | Where |
| --- | --- |
| Admin | `is_admin` on the account (see above). |
| Quizmaster (venue or league-wide) | **League Quizmasters** (`/admin/league_quizmaster`), or an e-mail invitation from the league page `/admin/leagues/<id>`. |
| Venue publican | **Venue Publicans** (`/admin/venue_publican`), or an invitation from the league page. |
| Pub publican | The pub page `/admin/pubs/<id>` (by username or e-mail of an active account), or an invitation from there; also the publican step of the setup wizard (`/quizmaster/setup/<pub id>`). See [Pubs & Pub Groups](pubs.md#publicans). |

Publicans can add and remove quizmasters of their own venue themselves on
`/quizmaster/venue` and invite new ones; they cannot grant league-wide
quizmaster rights or make anyone a publican. Invitations work for people who do not have an account
yet: the link creates the account and grants the role in one step. Details on
invitations are in [Publican Guide](../user-guide/publican.md#invitations).

Every grant and revoke is written to the audit log (`role_grant`,
`role_revoke`).

## Deactivating or deleting an account

There are three ways to take an account out of use:

1. **Deactivate** (`is_active` off): reversible. All data stays; the person
   loses every right immediately.
2. **The user deletes their own account** on the profile page
   (`POST /auth/delete-account`). The account is anonymised, not removed:
   username becomes `deleted_user_<id>`, the e-mail address, names, picture,
   password and social logins are cleared, the account is deactivated, roles,
   API keys, connected MCP apps, wallet passes, push subscriptions and the
   night-mail consent go. Player-table rows keep the attendance without the
   name. Admin accounts cannot delete themselves this way.
3. **An admin deletes the account** (trash icon in `/admin/user`). The row is
   removed. Before that, roles are revoked, team memberships, join requests,
   social logins, attendance and player-table rows are deleted, and
   references (team owner, QR redemptions, results entered, change logs)
   are set to empty so the league history stays intact.

In both delete cases the audit log keeps its entries, but shows the
anonymised name `deleted_user_<id>` instead of the old username.

## Data export

Users download everything stored about them as JSON from their profile
(`/auth/export-data`). Point users there for GDPR access requests.

## Audit trail

Creating, changing and deleting accounts in the admin area, admin rights and
role grants are logged at `/admin/audit`. For user accounts the log stores
only `id`, `is_admin`, `is_active`, `is_verified` and `language`, never names
or addresses. See the audit section of the [Admin Panel](admin-panel.md#audit-log).

## Related pages

- [Roles and Permissions](roles-and-permissions.md)
- [User Accounts](../user-guide/user-accounts.md)
- [Social Login](../integrations/social-login.md)
- [Team Management](team-management.md)
- [Pubs & Pub Groups](pubs.md)
