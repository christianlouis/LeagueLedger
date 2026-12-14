# App, Notifications & Wallet

LeagueLedger is a website, but on your phone it can behave like an app: you
can put it on your home screen, scan codes without a signal, get a mail or a
push message when the results are out, and carry your team's standing in
Apple Wallet or Google Wallet. Everything on this page is optional.

## Installing LeagueLedger as an app

There is nothing to download from an app store.

- **Android and desktop browsers** (Chrome, Edge and others): press
  **Install app** in the top bar, or use the browser's own "Install" or "Add
  to Home screen" menu entry. The button only appears where the browser
  offers installation.
- **iPhone and iPad**: open LeagueLedger in Safari, tap **Share** and then
  **Add to Home Screen**. LeagueLedger shows a short hint with these steps;
  close it with ×.

The installed app opens without the browser bars and starts on the same
pages as the website. You stay logged in as on the website. On an iPhone each
app on the home screen has its own login, so you sign in once inside the app.

## Finding your way in the app

Without browser bars there is no back arrow and no reload button, so the app
brings its own (only in the installed app; the website in a browser tab looks
as before):

- **Top bar**: **Back** returns to the page you came from. If you opened the
  app from a push message or a link, it goes to the page one level up
  instead (from a quiz night to the table, from a team's join page to the
  team), never out of the app. The circular arrow reloads the page. On the
  iPhone the swipe from the left edge works as well.
- **Tab bar at the bottom** (phones): **Overview** (your dashboard),
  **Table**, **Scan**, **My team** (or **Teams** while you are in none) and
  **More** (profile, pub page, all teams, contact, language, log out).
  Quizmasters and publicans get one more tab, **Quizmaster**, for entering
  results, the season plan and the pub; everything else stays the same, so a
  quizmaster who also plays finds the player tabs where everybody has them.
  Admin pages are under **More**.
- **Downloads** (CSV tables, certificates, calendar, images): on the iPhone
  they open in a separate viewer with **Done**, which brings you back to the
  app. From there you can share or save the file. Android downloads them as
  usual.
- **Error pages** ("Access denied", expired links) keep the bars, so there
  is always a way on.

Installed from a pub's pages, the app is that pub's app: it carries the pub's
name and logo as icon, uses its colours and starts on the pub's page
(see [White Label](../integrations/white-label.md)).

## Offline scans

Pub cellars often have no signal. Once you have opened LeagueLedger on your
phone, its scanner keeps working offline:

1. A banner says "You are offline. You can still scan QR codes; they are
   saved and redeemed later."
2. Open **Scan QR Code** in LeagueLedger (not the phone's camera app) and scan
   as usual, or type the code. The page confirms "You are offline. Code
   saved".
3. Back online, a box **Saved offline scans** appears with a button for each
   one: **Redeem saved code** or **Finish saved check-in**. Tap it to continue
   as if you had just scanned.

A saved code stays on the phone until you open it, so nothing is lost;
redeeming a code twice does no harm because LeagueLedger checks every code.
A saved **check-in** is only offered on the day you scanned it: a check-in
always counts for the quiz night of the day it is sent, so one from yesterday
is dropped instead of landing on the wrong night.
Up to 50 scans are kept. Other pages show "No connection" while offline.

!!! warning "Finish saved check-ins on the same day"
    A check-in counts for the quiz night of the day you *finish* it. Tap
    **Finish saved check-in** as soon as you have a signal again, at the latest
    before midnight.

## Mail after the quiz night

The morning after a quiz night you played, LeagueLedger can send you one
e-mail with

- your team's place, quiz points and league points,
- the season table (top five and your own team),
- the next planned quiz night,
- links to the night page and the league page.

It is **off by default**. Switch it on

- under **Profile → Mail after every quiz night** (tick the box, press
  *Save*), or
- right after checking in or redeeming a code, where the confirmation page
  offers "Yes, send me a mail after every quiz night."

You only get a mail for nights on which you were on the player list with your
own account (check-in, QR code or winner card, or the quizmaster linked your
username) and your team has a result. Your e-mail address must be verified.
Mails go out from 09:00 the next morning, or soon after publishing if the
results come later. Every mail has a one-click unsubscribe link; you can also
untick the box in your profile. The mail only works if the operator of your
LeagueLedger site runs the mail job (see [Night Mail](../deployment/night-mail.md)).

## Push notifications

Push notifications are short messages on your phone or computer, even when
LeagueLedger is closed. You get

- **results are out**: after a quiz night you played is published (same
  rule as the mail above). Between 23:00 and 08:00 nothing is sent; those
  messages follow in the morning.
- **join requests**, if you are a captain: as soon as somebody asks to join
  your team, from the team page or with a winner card.

To switch them on, open **Profile → Push notifications** on the device that
should get them and press **Switch on push notifications**; your browser asks
for permission. The setting is per device: repeat it on every phone or
computer you want messages on, and press **Switch off push notifications** to
stop them.

- The section only appears if your operator has set up push and your browser
  supports it.
- On **iPhone and iPad**, push only works in the installed app: add
  LeagueLedger to the home screen first (see above) and open it from there.
- "Notifications are blocked in this browser" means you said no earlier;
  allow notifications for the site in the browser or phone settings, then try
  again.

## Team pass in your wallet

If your operator has set it up, team members see **Team pass for your phone**
on their team page with **Add to Apple Wallet** and/or **Add to Google
Wallet**. The pass shows the team, the league, the current place, league
points, rank and the next quiz night. It updates itself after every quiz
night. Its QR code links to the public team page; nothing personal is on the
pass.

- Only members of the team can add its pass.
- **Remove my pass (stops updates)** on the team page stops the updates;
  delete the pass from your wallet yourself.
- If you leave the team or delete your account, the pass stops working.

Operators: see [Wallet Passes](../integrations/wallet-passes.md).
