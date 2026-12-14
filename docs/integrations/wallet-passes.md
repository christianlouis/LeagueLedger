# Wallet passes (Apple Wallet, Google Wallet)

Issue #180. Players add a **team pass** from their team page (`/teams/<id>`,
box "Team-Pass fürs Handy"). Only team members see the box, and only for the
wallets that are configured. The pass shows:

- team name, league, place in the current season (`3/12`), league points, rank title
- next planned quiz night (Apple also shows the pass on the lock screen around it)
- back side: season, venue, nights this season, wins, link to the team page, privacy note
- QR code: the public team page URL. **No personal data on the pass or in the QR code.**

## How updates work

`app.wallet.refresh_passes` runs every 10 minutes in the app (background loop in
`app/main.py`). It recomputes every pass and compares a content hash. When the
content changed (result published, night planned, team renamed) it

- pushes every registered iPhone via APNs (empty payload, topic = pass type id);
  the phone then fetches the new pass from the PassKit web service, and
- PATCHes the Google Wallet object (404 = never saved, ignored).

Two replicas are safe: the hash is swapped with a compare-and-set UPDATE, only
the winner pushes. Passes of players who left the team or deleted their account
are **voided** (Apple `voided`, Google `INACTIVE`) and deleted 7 days later.
Players can remove their pass on the team page (same effect).

## News on the pass (night sign-ups)

The pass carries one short news line (`app/night_signups.py`, `current_news`).
Apple shows it as the first back field with `changeMessage`, so a new line pops
up on the lock screen; Google gets it as a text module plus an `addMessage`
call with `TEXT_AND_NOTIFY` (Google allows only a few notifying messages per
pass and day; beyond that the line is still on the pass, without a buzz).
`wallet_passes.news_key` remembers the last line sent, so a line notifies once.

The newest of these wins:

| Kind | Who | Who sees it |
|------|-----|-------------|
| Team message | captain, team admin, owner (3 a day) | the team |
| Night message | quizmaster / publican on the season plan (3 a night a day) | signed-up teams, or the whole league |
| Cancellation | written when a night with sign-ups is cancelled | signed-up teams |
| Evening before, from 18:00 | computed | signed-up teams |
| Quiz day, from 10:00 | computed | every team of the league |

Manual lines show for 24 hours, reminders end 3 hours after the start. Manual
lines also go out as Web Push to members who turned push on, and refresh the
affected passes at once (no wait for the loop).

Sign-up ("we will probably come") is not a reservation: members click it on
the team page (`POST /teams/{id}/nights/{event_id}/signup|withdraw`); the
quizmaster sees the teams on the season plan, the pub on its booking page.
Table: `team_night_signups`; news: `wallet_news` (Alembic 0023).

## Routes

| Route | Who |
|---|---|
| `POST /wallet/teams/{id}/apple` → `GET /wallet/passes/{serial}.pkpass` | member, session + CSRF |
| `POST /wallet/teams/{id}/google` → redirect to `pay.google.com/gp/v/save/<jwt>` | member, session + CSRF |
| `POST /wallet/passes/{serial}/remove` | owner of the pass |
| `/wallet/apple/v1/...` (devices, registrations, passes, log) | iPhones, `Authorization: ApplePass <token>` |

The PassKit `authenticationToken` is an HMAC of the serial with `SECRET_KEY`
(nothing secret stored). Rotating `SECRET_KEY` breaks updates of existing passes
(players re-add them).

## Configuration

Nothing shows up until a wallet is configured.

### Apple Wallet

| Env | Value |
|---|---|
| `APPLE_WALLET_PASS_TYPE_ID` | your Pass Type ID, e.g. `pass.org.example.team` |
| `APPLE_WALLET_TEAM_ID` | Apple team id (falls back to `APPLE_TEAM_ID`) |
| `APPLE_WALLET_CERT` | Pass Type ID certificate, PEM |
| `APPLE_WALLET_KEY` | its private key, PEM |
| `APPLE_WALLET_KEY_PASSWORD` | optional |
| `APPLE_WALLET_WWDR_CERT` | Apple WWDR intermediate **G4**, PEM |

Each PEM can also be given as a file via `<NAME>_FILE`. Literal `\n` in env
values are accepted.

Getting them: developer.apple.com → Certificates, IDs & Profiles → Identifiers →
**Pass Type IDs** → `+` (e.g. `pass.org.example.team`) → Create Certificate with a
CSR → download `pass.cer`. Convert:

```bash
openssl req -new -newkey rsa:2048 -nodes -keyout wallet.key -out wallet.csr -subj "/CN=LeagueLedger Wallet"
# upload wallet.csr, download pass.cer
openssl x509 -inform DER -in pass.cer -out wallet-cert.pem
curl -sO https://www.apple.com/certificateauthority/AppleWWDRCAG4.cer
openssl x509 -inform DER -in AppleWWDRCAG4.cer -out wwdr-g4.pem
```

The certificate expires after a year; renew it before (existing passes keep
working, updates stop while it is expired).

The pass tells the iPhone to fetch updates from
`<LEAGUELEDGER_BASE_URL>/wallet/apple`, so the base URL must be a public
`https` address with a valid certificate. Pushes go to `api.push.apple.com`
over HTTP/2; allow that outbound connection.

### Google Wallet

| Env | Value |
|---|---|
| `GOOGLE_WALLET_ISSUER_ID` | issuer id from pay.google.com/business/console → Google Wallet API |
| `GOOGLE_WALLET_SERVICE_ACCOUNT` | service account key JSON (or `GOOGLE_WALLET_SERVICE_ACCOUNT_FILE`) |

The service account JSON needs `client_email` and `private_key`
(`private_key_id` and `token_uri` are optional). The app connects to
`oauth2.googleapis.com` and `walletobjects.googleapis.com`.

Setup: enable the *Google Wallet API* in the GCP project, create a service
account with a JSON key, add the service account e-mail as a user of the issuer
account in the Pay & Wallet Console. The Generic class
`<issuer>.leagueledger_team` is created by the first save link. Until Google
approves the issuer for production, only test users of the issuer can save passes.
