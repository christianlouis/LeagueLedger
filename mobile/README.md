# LeagueLedger store app (iOS & Android)

One generic app for the App Store and Google Play: a thin Expo shell around
`https://app.leagueledger.net`. All screens come from the web app, so a
feature is built once. What the shell adds natively (home-pub picker, sign-in
in the system browser, push, Apple Wallet, downloads, app links, Android back
button) is described in `docs/integrations/mobile-app.md`.

Same tool chain as DocuElevate: Expo SDK 58, EAS Build in the cloud (no Xcode
or Android Studio needed), EAS Submit to TestFlight / Play Console.

## Layout

```
App.tsx            first start: pub picker, then the web shell
src/WebShell.tsx   web view + native parts (login, push, wallet, downloads, links)
src/PubPicker.tsx  "Where do you play?" (GET /mobile/pubs)
src/login.ts       PKCE sign-in in the system browser -> /mobile/login/exchange
src/push.ts        Expo push permission + token
src/links.ts       which link stays in the web view (pure, tested)
scripts/*.test.mjs node --test
.eas/workflows/    build both platforms on merge to main, iOS -> TestFlight
```

## Develop

```bash
cd mobile
nvm use            # Node 22
npm ci
npm test && npm run lint && npm run type-check
npx expo start     # needs a development build for the native modules
```

`app.json -> extra.baseUrl` points the shell at another server (e.g. a local
LeagueLedger on your LAN) for testing.

## One-time setup (Christian)

1. `cd mobile && npx eas-cli@latest init` – creates the Expo project
   `@christianlouis/leagueledger` and writes `extra.eas.projectId` into
   `app.json` (commit that change).
2. expo.dev → project → GitHub: link `christianlouis/LeagueLedger`, base
   directory `mobile` (turns on `.eas/workflows/create-builds.yml`).
3. App Store Connect → Apps → **+** → New App: iOS, name "LeagueLedger",
   bundle ID `net.leagueledger.app` (EAS registers it on the first build, or
   create it under Certificates, IDs & Profiles with Push Notifications and
   Associated Domains), SKU `leagueledger`. Put its Apple ID (number) into
   `eas.json -> submit.production.ios.ascAppId`.
4. `npx eas-cli@latest credentials -p ios` → let EAS create the distribution
   certificate, provisioning profile and push key, and add an App Store
   Connect API key (needed for automatic TestFlight uploads).
5. Server: set `MOBILE_IOS_APP_IDS=975U2ZESBM.net.leagueledger.app` so the
   universal links work.

Android (later, no device needed to build): Play Console app
`net.leagueledger.app`, service account JSON as
`mobile/google-play-service-account.json` (git-ignored) or as an EAS secret,
then `MOBILE_ANDROID_PACKAGE` + `MOBILE_ANDROID_SHA256` on the server.

## Release

Merge to `main` with changes under `mobile/` → EAS builds iOS + Android and
uploads iOS to TestFlight. Manual: `npx eas-cli build -p ios --profile
production --auto-submit`. Build numbers are managed remotely by EAS.
