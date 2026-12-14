# Store App (iOS & Android)

LeagueLedger is in the App Store and Google Play as **one generic app**. It
is a thin native shell (Expo / React Native, folder `mobile/`) around the web
app at `app.leagueledger.net`: every page, every feature and the pub look
(white label) come from the server, so a feature is built once and shows up in
the browser, the installed web app (PWA) and the store app at the same time.
Server-only changes need no new app release.

## What the shell does natively

| Feature | How |
|---|---|
| Home pub | First start asks "Where do you play?" (`GET /mobile/pubs`, demo pubs left out) and opens `/?pub=<slug>` once. After that the session and the player's home pub (profile) decide. Opened through a link (QR poster, invitation), the picker is skipped. |
| Navigation | The web app's own app bar and role tabs (`static/js/app-nav.js`). The shell adds `LeagueLedgerApp/<version>` to the user agent and sets `window.LLApp` and `html.ll-standalone` before the page loads. iOS swipe-back and the Android back button go back in the web view. |
| Sign-in | Google and Apple refuse sign-ins in embedded web views, so every `/auth/login` and `/auth/oauth-login/<provider>` link opens the system browser (ASWebAuthenticationSession / Custom Tab, ephemeral) instead. See the hand-over below. |
| Push | Expo push (forwards to APNs/FCM, no Apple/Google push keys on the server). Every message that goes out as Web Push also goes to the app (`app/push.py` → `app/mobile.py`). The switch on the profile page talks to the app inside the web view. Right after the first sign-in the app asks once for permission. |
| Notification tap | Opens `data.url` (always a path on our site) in the web view. |
| Apple Wallet | `.pkpass` links open Safari's "Add to Apple Wallet" sheet. `POST /wallet/teams/<id>/apple` redirects to `/wallet/passes/<serial>.pkpass?t=<token>`; the token is bound to the serial and valid ten minutes, because Safari has no session cookie. Google Wallet's save link opens in the phone's browser / Wallet app. |
| Score-sheet photo | The existing `<input type="file" capture>` opens the camera (`NSCameraUsageDescription`, Android `CAMERA`). |
| Downloads (CSV, PDF, ICS) | iOS: fetched in the page with the session and handed to the share sheet. Android: the system download manager. |
| App links | `https://app.leagueledger.net/teams/…`, `/leagues/…`, `/pubs/…`, `/qr/…`, `/redeem/…`, `/checkin/…`, `/invite/…`, `/leaderboard…`, `/dashboard…`, `/quizmaster…` open in the app once it is installed. |
| Offline | A native "No connection" screen with retry. |

## Sign-in hand-over

```
app                         system browser                       server
 | verifier (48 random bytes), challenge = base64url(sha256(verifier))
 |-- open /mobile/login?challenge=…[&provider=google] ------------>|
 |                            normal login (password/Google/Apple) |
 |                            /mobile/login/done: "Open the app" (tap = same-origin POST)
 |<-- leagueledger://auth?code=… (one-time, 2 minutes) ------------|
 |-- web view: /mobile/login/exchange?code=…&verifier=…[&next=…]
 |   header X-LeagueLedger-App: 1 ------------------------------->| session cookie in the web view
```

* Codes are stored as SHA-256 hashes (`mobile_login_codes`), spent with a
  compare-and-set UPDATE (safe with several replicas), and only work with the
  verifier of the app that started the flow (PKCE, RFC 7636). An app that
  hijacks the `leagueledger://` scheme on Android gets a code it cannot use.
* The tap on "Open the app" stops a foreign page from sending a signed-in
  browser's account to the app silently.
* The exchange needs the `X-LeagueLedger-App` header, which a link on a
  foreign page cannot add, so a planted code cannot log a browser into
  someone else's account.

## Server settings

| Variable | Default | Purpose |
|---|---|---|
| `MOBILE_PUSH_ENABLED` | `1` | `0` stops push to the app. |
| `EXPO_ACCESS_TOKEN` | – | Only once "Enhanced push security" is switched on in the Expo project. |
| `MOBILE_IOS_APP_IDS` | – | e.g. `975U2ZESBM.net.leagueledger.app`; serves `/.well-known/apple-app-site-association` (universal links + password autofill). 404 while empty. |
| `MOBILE_ANDROID_PACKAGE` | – | `net.leagueledger.app` |
| `MOBILE_ANDROID_SHA256` | – | SHA-256 fingerprint(s) of the app signing key (Play Console → App integrity), comma separated; serves `/.well-known/assetlinks.json`. |

Both `.well-known` files must be reachable without redirects on
`app.leagueledger.net`.

## Privacy

Per phone only the Expo push token, the platform and the app version are
stored (`mobile_devices`). They are deleted when push is switched off, when
Expo reports the app as uninstalled, after five failed sends, and with the
account. Push texts go through Expo (USA), like Web Push goes through
Apple/Google/Mozilla; they hold team names and places, no contact data.

## Building and releasing

See `mobile/README.md`: EAS Build in the cloud (no Xcode needed), an EAS
Workflow builds both platforms on every merge to `main` that touches
`mobile/` and sends the iOS build to TestFlight.
