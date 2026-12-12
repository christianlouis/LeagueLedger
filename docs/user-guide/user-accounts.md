# User Accounts

You can browse league tables, quiz night pages and pub pages, and book a
table, without an account. You need one to check in at a quiz night, redeem a
QR code or winner card, create, claim or join a team, or work as quizmaster
or publican.

## Registering

Go to **Sign In → Create an account** (`/auth/register`) and enter:

- a **username** (3 to 30 characters: letters, digits, `_` and `-`; unique, case is ignored),
- your **e-mail address** (one account per address),
- a **password**, twice. It needs at least 8 characters, a lower-case
  letter, an upper-case letter, a digit and one of these special characters:
  `! @ # $ % ^ & * ( ) , . ? " : { } | < >`. Other characters such as `-`
  or `_` are allowed but do not count as the special character.

LeagueLedger then sends a verification e-mail. Open the link within
**24 hours**; a welcome mail follows and you can log in. Accounts with a
password cannot log in before the address is verified.

If the mail did not arrive, try to log in anyway: the error message has a
**Resend verification email** button. A new mail can be sent at most once
per hour.

!!! tip "Faster: log in with Google, Apple & co."
    A provider login (see below) skips the password and, when the provider
    confirms your e-mail address, also the verification mail.

## Logging in

At **Sign In** (`/auth/login`) you have two options:

- **Username or e-mail address plus password.** After 5 failed attempts for
  one account (or 60 from one network) within 5 minutes, logins are paused
  for a few minutes.
- **A provider button** such as *Sign in with Google*, *Sign in with Apple*,
  GitHub, Facebook, LinkedIn, Microsoft, Discord, netID or a login of your
  league's own. Only the providers your operator has set up are shown; see
  [Social Login](../integrations/social-login.md). The first provider login
  creates an account, or signs you into the existing account with the same
  e-mail address if the provider confirms that address.

After logging in you go back to where you came from (a QR code, the check-in
page, an invitation, a team page); otherwise to your **Dashboard**. You stay
logged in on that device for about two weeks or until you choose **Log out**.

If the login page keeps coming back, make sure your browser accepts cookies.

### Forgotten password

**Forgot Password?** on the login page (`/auth/forgot-password`) sends a
reset link that is valid for 24 hours. For privacy, the page does not say
whether an address is registered. Signed in, you change your password at
**Profile → Change Password** (`/auth/change-password`).

## Your profile

**Profile** (`/auth/profile`) in the user menu holds all personal settings:

| Setting | What it does |
|---|---|
| Profile picture | **Change Picture** uploads a JPEG, PNG or WebP (up to 2 MB unless your operator set another limit). The image is scaled to at most 512×512 pixels and its metadata (e.g. location) is removed. **Remove Picture** deletes it. |
| Username | 3–30 characters: letters, digits, `_` and `-`. Must be unique. |
| Display name | Optional, 2–40 characters: Latin letters (including umlauts and accents), digits, spaces, `.`, `'` and `-`. The player table and public pages show it instead of your username. It cannot copy another user's username or display name. Leave it empty to show the username again. |
| Language | German or English, for the pages and for the e-mails sent to you. |
| Player table | **Hide me from the player table** removes you from the public player table of your leagues; your team still gets its points. |
| Mail after every quiz night | Off by default. See [App, Notifications & Wallet](phone-app.md#mail-after-the-quiz-night). |
| Push notifications | Per device, only shown if your operator has switched push on and your browser supports it. See [App, Notifications & Wallet](phone-app.md#push-notifications). |
| Your data | **Download my data**, see below. |
| Connected logins | Connect further login providers to this account, or disconnect them again. Only shown if your operator has set up provider logins. |
| Change Password | Opens the password form. |
| Privacy Settings | **Manage Privacy Settings**, see below. |
| Danger Zone | **Delete Account**, see below. |

### Connected logins

Under **Profile → Connected logins** press **Connect** next to a provider to
add it to the account you are signed in with. Because you prove both logins
in one go, the e-mail addresses do not have to match; this is the way to use
Apple's "Hide my e-mail" or a work Google account. A provider identity that
already belongs to another account is refused. Logins you connected here can
be removed with **Disconnect**; the login the account was created with stays.

## Privacy settings

**Privacy Settings** (`/auth/privacy-settings`) controls what other users see
on your public profile (`/auth/user/<id>`, linked from team member lists).
Each item can be *Everyone*, *Team Members* (members of your teams) or
*Private* (only you and admins):

| Item | Default |
|---|---|
| E-mail address | Private |
| Full name | Team Members |
| Teams | Everyone |
| Points | Everyone |
| Achievements | Everyone |
| Quiz nights attended | Team Members |

Setting *Points* to anything other than *Everyone* also hides you from the
public player table; it is the same switch as **Hide me from the player
table** on the profile page.

## Your data

**Download my data** (`/auth/export-data`) downloads everything stored about
your account as a JSON file: account details, login providers, privacy
settings, your mail-after-the-quiz-night consent, team memberships, join
requests, the quiz nights you played with your team's result, QR-code
redemptions and similar records. It never contains other people's e-mail
addresses.

## Deleting your account

**Profile → Danger Zone → Delete Account** asks once for confirmation and then
removes your account at once:

- your username becomes `deleted_user_<id>` and your e-mail address is
  replaced; your password, picture, names and login connections are removed,
  and the account is deactivated;
- your name disappears from every quiz night's player list, while the rows
  stay so that team results do not change;
- open join requests, quizmaster and publican roles, API keys, connected apps,
  push subscriptions and night-mail records are deleted, and wallet passes
  stop working;
- entries about you in the admin audit log lose your name.

Teams you played for keep their results and league points. Your team
memberships stay, listed under the anonymous name. Admin accounts cannot be
deleted on this page; ask another administrator.

## Roles

Everyone starts as a player. Quizmaster and publican rights are granted by an
admin or a publican, or through an invitation link sent by e-mail or shared
by the publican (e.g. via WhatsApp). An invitation link works once and for
14 days; open it, log in or register, and accept. See
[Roles and Permissions](../administration/roles-and-permissions.md).
