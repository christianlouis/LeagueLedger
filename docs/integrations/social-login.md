# Social Login

Besides username and password, players can sign in with an external login
provider. LeagueLedger ships with nine providers (`app/auth/`):

| Provider | id | Variables | Scopes requested |
|---|---|---|---|
| Sign in with Apple | `apple` | `APPLE_CLIENT_ID`, `APPLE_TEAM_ID`, `APPLE_KEY_ID`, `APPLE_PRIVATE_KEY` | `name email` |
| Google | `google` | `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | `openid email profile` |
| Authentik (any OIDC provider) | `authentik` | `AUTHENTIK_CLIENT_ID`, `AUTHENTIK_CLIENT_SECRET`, `AUTHENTIK_CONFIG_URL`, optional `AUTHENTIK_DISPLAY_NAME` | `openid email profile` |
| Facebook | `facebook` | `FACEBOOK_CLIENT_ID`, `FACEBOOK_CLIENT_SECRET` | `email public_profile` |
| GitHub | `github` | `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET` | `user:email` |
| Microsoft | `microsoft` | `MICROSOFT_CLIENT_ID`, `MICROSOFT_CLIENT_SECRET`, `MICROSOFT_TENANT` (default `common`) | `openid profile email User.Read` |
| Discord | `discord` | `DISCORD_CLIENT_ID`, `DISCORD_CLIENT_SECRET` | `identify email` |
| LinkedIn | `linkedin` | `LINKEDIN_CLIENT_ID`, `LINKEDIN_CLIENT_SECRET` | `openid profile email` |
| netID | `netid` | `NETID_CLIENT_ID`, `NETID_CLIENT_SECRET`, `NETID_TOKEN_SIGNING_ALG` (default `RS256`), `NETID_VALIDATE_TOKENS` (default `true`) | `openid email profile` |

A provider's button appears on the login page only when its client could be
set up at start-up, i.e. when all of its required variables are set (for
Authentik: when the discovery document at `AUTHENTIK_CONFIG_URL` could be
loaded). Changes to these variables need a restart. Only sign-in scopes are
requested; no refresh tokens are stored.

## Callback URL

Register this redirect URI at every provider, with your public address:

```text
https://<your domain>/auth/oauth-callback/<id>
```

for example `https://<your domain>/auth/oauth-callback/google`. LeagueLedger
builds it from `LEAGUELEDGER_BASE_URL`; only when that is empty does it use the
address of the incoming request (fine for local development, wrong behind a
TLS-terminating proxy). For local testing, most providers also accept
`http://localhost:8000/auth/oauth-callback/<id>` as an additional URI; Apple
does not.

The login starts at `/auth/oauth-login/<id>`. The old routes `/auth/oauth-login`
and `/auth/oauth-callback` without an id still redirect to Authentik.

## How logins are matched to accounts

The rules live in `app/auth/linking.py`:

1. A login whose provider identity (provider id + subject id) is already bound
   to an account logs into that account.
2. Otherwise an account with the same e-mail address is linked only if the
   address counts as **verified**: the provider says so (`email_verified`), or
   the provider is listed in `OAUTH_TRUSTED_EMAIL_PROVIDERS`. Google, Apple,
   LinkedIn, netID and OIDC providers send the claim; GitHub and Discord report
   the verification state of the address; **Facebook and Microsoft never count
   as verified**.
3. **Admin accounts are never linked to a new provider by e-mail.** Use
   *Connected logins* (below), or `ADMIN_OAUTH_PROVIDER` for the `ADMIN_EMAIL`
   account.
4. If a verified login is linked to an account whose own e-mail was never
   verified (someone pre-registered the address), that account's password and
   other provider links are removed, so the squatter loses access.
5. Otherwise a new account is created; it counts as verified when the provider
   vouches for the address.

Users who hide their e-mail with Apple get an `@privaterelay.appleid.com`
address and therefore a new, separate account, unless they connect Apple from
their profile first.

### Connected logins

A signed-in user can connect further providers under **Profile → Connected
logins** (`/auth/connect/<id>`, a per-session token protects the link). The
round trip binds the provider's subject id to the signed-in account; no e-mail
matching is involved, so this also works for admins and Apple relay addresses.
An identity already bound to another account is refused. Logins connected this
way can be disconnected again (`POST /auth/disconnect/<id>`); the login the
account was created with stays.

### Operator settings

| Variable | Purpose |
|---|---|
| `OAUTH_TRUSTED_EMAIL_PROVIDERS` | Comma-separated provider ids (e.g. `authentik`) whose e-mail addresses count as verified even without an `email_verified` claim. Only list identity providers you control and that verify addresses themselves. |
| `ADMIN_OAUTH_PROVIDER` | Provider id through which the `ADMIN_EMAIL` admin may sign in. On start-up the admin account is reserved for that provider; the first login binds its subject id, provided the e-mail counts as verified. Accounts already bound to a provider are left alone. |
| `AUTHENTIK_DISPLAY_NAME` | Label of the Authentik button, e.g. "Quizmaster login" (players do not know what Authentik is). |

## Google

1. In the [Google Cloud Console](https://console.cloud.google.com/), open
   **Google Auth Platform → Branding**: app name, support e-mail, logo, home
   page, privacy policy (`https://<your domain>/privacy`) and your authorised
   domain.
2. **Audience**: user type *External*, then **Publish app**. Only `openid`,
   `email` and `profile` are used, so no verification review is needed.
3. **Clients → Create client → Web application**, add the callback URL.
4. Set `GOOGLE_CLIENT_ID` (`….apps.googleusercontent.com`) and
   `GOOGLE_CLIENT_SECRET`.

## Sign in with Apple

Needs a paid Apple Developer account (Account Holder or Admin). In
[Certificates, Identifiers & Profiles](https://developer.apple.com/account/resources/identifiers/list):

1. **App ID** (Identifiers → + → App IDs → App) with the capability
   **Sign in with Apple** (enable as a primary App ID). Apple requires one even
   for web-only login.
2. **Services ID** (Identifiers → + → Services IDs), e.g. `org.example.signin`.
   This identifier is `APPLE_CLIENT_ID`. Enable **Sign in with Apple** →
   Configure: the primary App ID from step 1, your domain, and the return URL
   `https://<your domain>/auth/oauth-callback/apple`.
3. **Key** (Keys → +) with **Sign in with Apple**, linked to the App ID.
   Download `AuthKey_<KEYID>.p8` (only possible once). The key id is
   `APPLE_KEY_ID`, the file content is `APPLE_PRIVATE_KEY`.
4. Your 10-character **Team ID** (top right in the portal) is `APPLE_TEAM_ID`.

```bash
APPLE_CLIENT_ID=org.example.signin
APPLE_TEAM_ID=ABCDE12345
APPLE_KEY_ID=XYZ987WVUT
APPLE_PRIVATE_KEY="-----BEGIN PRIVATE KEY-----\nMIGT...\n-----END PRIVATE KEY-----"
```

`APPLE_PRIVATE_KEY` may contain real line breaks or literal `\n`. The client
secret JWT is generated from the key for every login (valid 5 minutes), so
nothing expires after six months.

- Apple accepts neither `localhost` nor plain `http` return URLs. Test locally
  through a tunnel and add that host to the Services ID.
- Apple posts the callback cross-site (`form_post`). `POST
  /auth/oauth-callback/apple` encrypts the fields and redirects to the GET
  callback, where the `SameSite=Lax` session cookie is available for the state
  and nonce checks. The ID token is verified against Apple's keys.
- Apple sends the user's name only on the very first authorisation. After an
  account deletion the user signs in without a name and can set it in the
  profile.

## Authentik or another OIDC provider

Create an OAuth2/OpenID provider and application, with the callback URL
`https://<your domain>/auth/oauth-callback/authentik`. Set
`AUTHENTIK_CLIENT_ID`, `AUTHENTIK_CLIENT_SECRET` and `AUTHENTIK_CONFIG_URL`
(the `…/.well-known/openid-configuration` URL of the application). If the
provider does not send `email_verified: true`, fix the scope mapping or list it
in `OAUTH_TRUSTED_EMAIL_PROVIDERS` (only if it verifies addresses itself).

## Facebook

1. At [Facebook Developers](https://developers.facebook.com/) create an app and
   add the product **Facebook Login → Web**.
2. Under **Facebook Login → Settings** add the callback URL as a valid OAuth
   redirect URI.
3. Copy App ID and App Secret from **Settings → Basic** into
   `FACEBOOK_CLIENT_ID` and `FACEBOOK_CLIENT_SECRET`.

## GitHub

1. **Settings → Developer settings → OAuth Apps → New OAuth App**.
2. Homepage URL: your instance; Authorization callback URL: the callback URL.
3. Generate a client secret and set `GITHUB_CLIENT_ID` and `GITHUB_CLIENT_SECRET`.

LeagueLedger reads the primary e-mail address through the `user:email` scope,
including whether GitHub has verified it.

## Microsoft

1. In the [Azure portal](https://portal.azure.com/) open **App registrations →
   New registration**. Choose the supported account types, e.g. "Accounts in
   any organizational directory and personal Microsoft accounts".
2. Add the callback URL as a **Web** redirect URI.
3. Create a client secret under **Certificates & secrets**.
4. Set `MICROSOFT_CLIENT_ID`, `MICROSOFT_CLIENT_SECRET` and `MICROSOFT_TENANT`
   (`common` for multi-tenant, or your tenant id).

The profile comes from Microsoft Graph (`/me`). Its `mail`/`userPrincipalName`
is set by the tenant and therefore never treated as verified.

## Discord

1. In the [Discord Developer Portal](https://discord.com/developers/applications)
   create an application.
2. Under **OAuth2** copy the Client ID, reset/copy the Client Secret and add the
   callback URL as a redirect.
3. Set `DISCORD_CLIENT_ID` and `DISCORD_CLIENT_SECRET`.

## LinkedIn

1. In the [LinkedIn Developer Portal](https://www.linkedin.com/developers/)
   create an app (it must be linked to a LinkedIn page).
2. Add the product **Sign In with LinkedIn using OpenID Connect**.
3. Under **Auth** add the callback URL and copy Client ID and Client Secret into
   `LINKEDIN_CLIENT_ID` and `LINKEDIN_CLIENT_SECRET`.

LeagueLedger uses the OpenID Connect scopes `openid profile email` and the
`/v2/userinfo` endpoint; the old `r_liteprofile`/`r_emailaddress` scopes are
not used.

## netID

1. In the [netID Developer Zone](https://developer.netid.de/) add a **service**
   with your domain, privacy policy and terms URLs.
2. Add a **client** of type *Website* with the callback URL and token signing
   *RS256*.
3. Set `NETID_CLIENT_ID` and `NETID_CLIENT_SECRET`. Keep
   `NETID_VALIDATE_TOKENS=true` so the ID token signature is checked.
4. Test with the test users of your service, then request the service release
   for production.

See the [netID technical documentation](https://developer.netid.de/single-sign-on-integration/technical-details/)
and the [styleguide](https://developer.netid.de/single-sign-on-integration/styleguide/).

## Troubleshooting

- **Button missing**: a required variable is empty, the provider could not be
  initialised at start-up (check the log), or the app was not restarted.
- **"redirect_uri mismatch"**: the URI registered at the provider must match
  `LEAGUELEDGER_BASE_URL` + `/auth/oauth-callback/<id>` exactly, including
  `https`.
- **"invalid state"**: the session cookie was lost during the round trip, e.g.
  the login was started on another host name than the callback.
- **A second account was created**: the provider did not confirm the e-mail
  address (see the linking rules). Delete the new account and connect the
  provider from the original account's profile.
