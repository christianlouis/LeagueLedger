# User Accounts

You can browse league tables, quiz night pages and pub pages without an
account. You need one to check in at a quiz night, claim a team or a winner
card, join a team, or work as quizmaster or publican.

## Registering

Go to **Register** (`/auth/register`) and enter:

- a **username** (unique, case is ignored),
- your **e-mail address** (one account per address),
- a **password** with at least 8 characters, including a lower-case letter,
  an upper-case letter, a digit and a special character such as `!` or `?`.

LeagueLedger then sends a verification e-mail. Open the link within
**24 hours**; after that a welcome mail follows and you can log in. Accounts
with a password cannot log in before the address is verified. If the mail did
not arrive, try to log in: the error message offers to send it again (at most
once per hour).

## Logging in

At **Log in** (`/auth/login`) you have two options:

- **Username or e-mail address plus password.** Tick *Remember me* on your own
  device. After 5 failed attempts for one account (or 60 from one network)
  within 5 minutes, logins are paused for a few minutes.
- **A login provider button**, e.g. Google, Apple, GitHub or a "Quizmaster
  login". Only the providers your operator has set up are shown; see
  [Social Login](../integrations/social-login.md). The first provider login
  creates an account, which counts as verified when the provider confirms the
  e-mail address.

If you came from a QR code, a check-in poster or an invitation link, you are
sent back there after logging in.

### Forgotten password

**Forgot password** (`/auth/forgot-password`) sends a reset link that is valid
for 24 hours. For privacy, the page does not say whether an address is
registered. Signed in, you change your password at **Change Password**
(`/auth/change-password`).

## Your profile

**Profile** (`/auth/profile`) in the user menu holds all personal settings:

| Setting | What it does |
|---|---|
| Profile picture | JPEG, PNG or WebP up to 2 MB (operator setting). The image is re-encoded and scaled to at most 512×512 px; metadata is dropped. |
| Username | 3–30 characters: letters, digits, `_` and `-`. Must be unique. |
| Display name | Optional, 2–40 characters (Latin letters, digits, spaces, `.`, `'`, `-`). Public tables show it instead of your username. It cannot copy another user's name. Leave it empty to show the username again. |
| Language | German or English, for the pages and for e-mails sent to you. |
| Player table | *Hide me from the player table* removes you from the public player table of your leagues; your team still gets its points. |
| Mail after every quiz night | Off by default. When on, you get a summary mail the morning after every night you played, with a one-click unsubscribe link. |
| Push notifications | Per device, if the operator enabled Web Push: "results are out" after nights you played and, as captain, join requests. On iPhone/iPad only in the installed app. |
| Connected logins | Connect further login providers (e.g. Google or Apple) to this account, or disconnect them again. See below. |

### Connected logins

Under **Profile → Connected logins** you can add a provider login to the
account you are signed in with. Because you prove both logins in one go, the
e-mail addresses do not have to match; this is the way to use Apple's "Hide my
e-mail" or to add Google to an admin account. A provider identity that already
belongs to another account is refused. Logins you connected here can be
disconnected; the login the account was created with stays.

## Privacy settings

**Privacy Settings** (`/auth/privacy-settings`) controls what other users see
on your public profile (`/auth/user/<id>`). Each item can be *Everyone*,
*Team Members* (members of your teams) or *Private* (only you and admins):

| Item | Default |
|---|---|
| E-mail address | Private |
| Full name | Team Members |
| Teams | Everyone |
| Points | Everyone |
| Achievements | Everyone |
| Quiz nights attended | Team Members |

Setting *Points* to anything other than *Everyone* also hides you from the
public player table (the same switch as on the profile page).

## Your data

**Download my data** (`/auth/export-data`) returns everything stored about
your account as a JSON file: profile, settings, team memberships, quiz nights,
QR code redemptions and similar records. It never contains other people's
e-mail addresses.

## Deleting your account

**Profile → Danger Zone → Delete Account** removes your account at once:

- your username and e-mail are replaced by `deleted_user_<id>`, your password,
  picture, names and login connections are removed, and the account is
  deactivated;
- your name disappears from every quiz night's player list, while the rows stay
  so that team results do not change;
- open join requests, quizmaster and publican roles, API keys, connected MCP
  apps, push subscriptions and night-mail records are deleted, and wallet
  passes are voided;
- entries about you in the admin audit log lose your name.

Teams you played for keep their results and league points. Admin accounts
cannot be deleted on this page; ask another administrator.

## Roles

Everyone starts as a player. Quizmaster and publican rights are granted by an
admin or through an invitation link sent by e-mail or WhatsApp; see
[Roles and Permissions](../administration/roles-and-permissions.md).
