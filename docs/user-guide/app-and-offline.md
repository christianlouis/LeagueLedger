# App, offline scanning and push notifications

LeagueLedger can be installed as an app (PWA) on phones and desktops, scans QR
codes even without a connection and can notify players when results are online
(issue #181).

## Install as an app

- **Android / Chrome / Edge:** the browser offers "Install app"; the scan page
  and the profile also show an **"LeagueLedger als App installieren"** button.
- **iPhone / iPad (Safari):** Share → *Zum Home-Bildschirm*.

The app opens on the dashboard; a long press on the icon offers "Scannen"
directly. Icons are generated from the LeagueLedger monogram
(`app/static/images/pwa/`), the theme colour is the header green `#123c30`.

## Scanning without a connection

Pub basements often have no signal. On **QR-Code scannen** (`/dashboard/scan`):

1. **Kamera starten** scans in the page with the browser's own `BarcodeDetector`.
   Browsers without it (iPhone, Firefox) use the bundled `html5-qrcode`. If the
   camera cannot be used at all, the page says so: open the phone's camera app
   and point it at the code, or type the code.
2. **Online**, a scan opens the normal redeem page (team choice as before).
3. **Offline**, the code is saved on the phone (IndexedDB) with the scan time and
   shown as **"Wartet auf Verbindung"**. A `/redeem/<code>` link opened from the
   camera app while offline lands on the same page and is saved as well (once the
   app has been opened online at least once, so the service worker is installed).
4. As soon as the phone is online again the saved scans are sent automatically:
   by the service worker via Background Sync (Chrome/Android) and, everywhere,
   when a LeagueLedger page is opened or the `online` event fires. **Jetzt
   übertragen** sends them by hand.

Each saved scan then shows what happened:

| Status | Meaning |
|---|---|
| Wartet auf Verbindung | not sent yet |
| Wartet: Bitte melde dich an | the login expired; sign in and it is sent |
| Mit einem anderen Konto gescannt | scanned while another account was signed in on this phone; it waits for that account |
| Eingelöst: N Punkte für Team | booked |
| Schon eingelöst | you (or your team) had already redeemed it; nothing is booked twice |
| Bitte wähle das Team | you play in several teams of that league, or it is a winner card: tap **Team wählen** |
| abgelaufen / ungültig / aufgebraucht | the code could not be used |

### Rules (server side)

- `POST /redeem/sync` (JSON, session login, the usual CSRF origin check) redeems
  one queued code. It is **idempotent**: replaying a code the same user or their
  team already redeemed answers `already_redeemed`, so a scan sent twice (page and
  service worker at the same time, a retry after a dropped answer) is never booked
  twice. Entries are only removed from the phone after a definite answer.
- **Expiry:** the server's clock at the time of syncing decides. The scan time the
  phone reports is shown to the player but not trusted (it could be faked). A code
  that expired while the phone was offline is refused as expired.
- The team is chosen automatically only if the player has exactly one team in the
  code's league. Otherwise the player picks it on the normal redeem page.
- Scans are stored per account id. After a logout on a shared phone, another
  account never redeems someone else's saved scans.

### What is cached

The service worker (`/sw.js`, scope `/`) caches static files and two anonymous
pages: the offline page and the scan page, both fetched **without cookies**. Pages
with personal data are never cached; when the network fails, other pages show the
offline page. The cache name contains a hash of the worker and the cached files,
so every deploy replaces the old cache.

## Push notifications (opt-in)

Players switch push on per device under **Profil → Push-Benachrichtigungen**. When
a quiz night is published (quizmaster form or result webhook), members of the
teams with a result and the players on the night's player list who switched push
on get "Die Ergebnisse sind online" with a link to the night page. On iPhone, push
works only in the installed app (iOS 16.4+).

Push is **off** unless the server has all three variables:

| Variable | Value |
|---|---|
| `VAPID_PUBLIC_KEY` | application server key, base64url |
| `VAPID_PRIVATE_KEY` | matching private key: base64url (raw or DER) or the path to a PEM file; a secret |
| `VAPID_SUBJECT` | contact for the push services, `mailto:...` or `https://...` |

Generate a key pair once, e.g. with `vapid --gen` (py-vapid, installed with
pywebpush) or `npx web-push generate-vapid-keys`, and store it in the Kubernetes
secret. Changing the keys invalidates all subscriptions (players switch push on
again). Subscriptions the push service reports as gone are deleted; deleting an
account deletes its subscriptions.
