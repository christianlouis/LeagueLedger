# Frequently Asked Questions

Short answers to questions that come up at the pub, behind the bar and on the
server. Each answer links to the page with the details.

## For quizmasters

**I entered the results, but the league table did not change.**
The night is probably still a draft. Only **published** nights count; open
the night via **Edit** on the quizmaster page and press **Publish results**.
Planned and cancelled nights never count either. See the
[Quizmaster Guide](user-guide/quizmaster.md#draft-or-published).

**I made a typo in a result. Can I fix it?**
Yes, with **Edit** on the quizmaster page. You can correct the nights you
entered yourself; correcting every night of the venue needs the *may correct
every night* right from the publican or an admin. Nights delivered by
Quizarium are corrected by a new delivery from Quizarium, not in the form.

**The same team shows up twice with slightly different names.**
Case, umlauts, accents, punctuation and a leading *The/Die/Der/Das/Team* are
already ignored. For real look-alikes ("Quizly" vs. "Quizzly") use
**Teams & duplicates** (`/quizmaster/teams`) to merge them; the old spelling
is remembered for next time. Merging needs the *may merge teams* right. See
[Team Management](administration/team-management.md#merging-duplicate-teams).

**Two teams have the same points. Who wins?**
The smaller deviation in the estimate question. Teams that are still equal
share the placement and its league points.

**Do I have to type the score sheet?**
No, if the server has a Claude API key: photograph the sheet and the form is
prefilled. Check every row before saving; nothing is saved automatically.

**Can I print the winner cards before the quiz?**
Yes: **Print winner cards** next to the planned night in the season plan.
The codes stay the same when you print again after the quiz.

**A winner card went to the wrong team.**
Use **Reset card** next to the card on the quizmaster page. The card can then
be scanned again; memberships created with it stay. See
[QR Code Management](administration/qr-code-management.md#winner-cards).

**Can I cancel or move a planned night?**
Yes, in the season plan (`/quizmaster/schedule`). Cancelling is refused once
players have checked in or tables are booked; in that case you can still
change the start time, but not the day. See
[Event Management](administration/event-management.md#planning-the-season).

**How do I show the table on the pub's TV?**
**Open on the pub TV** on the quizmaster page opens a full-screen table that
updates itself when results are published.

**Where are the certificates for the season winners?**
**Certificates** on the quizmaster page, once the league has a season. See
the [Quizmaster Guide](user-guide/quizmaster.md#certificates).

## For publicans

**How do I set up a new pub?**
With the setup wizard (**Open setup wizard** on the quizmaster page): league
and points, colours and logo, season, quizmasters, QR poster and a trial
night. An admin creates the pub first. See the
[Publican Guide](user-guide/publican.md#setting-up-a-new-pub).

**How do I add a quizmaster for my venue?**
On **Manage &lt;venue&gt;** (`/quizmaster/venue`): add an existing account by
username or e-mail, or invite someone without an account by e-mail or
WhatsApp link. You also hand out the extra rights there. See the
[Publican Guide](user-guide/publican.md#the-venue-page).

**How do I change the colours and logo on the winners image?**
Also on `/quizmaster/venue`. A PNG with a transparent background works best.
See [Winners Image](user-guide/share-images.md).

**How do I edit our pub page or post news?**
**Edit showcase** on the venue page or on your pub page. See
[Pub Showcase, Social Posts & Own Domains](integrations/pub-showcase.md).

**Can guests book a table?**
Yes, if you switch on table booking at **Table booking** for your pub. See
[Table Booking](integrations/table-booking.md).

**Can I show the table on our own website?**
Yes: an iframe widget, public JSON and a WordPress plugin. See
[Website Embed, JSON & WordPress](integrations/embed-and-wordpress.md).

**Our league says it is paused.**
The pub's subscription has ended. Existing nights stay visible, but no new
nights can be planned or entered until the subscription is active again. See
[Pub Subscription Unlock](integrations/entitlements.md).

## For players

**Do I need an account?**
Not to look at tables, night pages or pub pages, and not to book a table. To
check in, redeem a code or join a team you need one; a login with Google,
Apple or another provider is enough. See
[User Accounts](user-guide/user-accounts.md).

**I did not get the verification e-mail.**
Check your spam folder, then try to log in: the error message has a
**Resend verification email** button (at most once per hour). The link in the
mail is valid for 24 hours.

**My team is already on the score sheet. How do I get into it?**
Scan the check-in code on the table (or a winner card) and pick the team under
*Already on the score sheet, but not registered yet?*. The first player of a
team that nobody registered yet becomes its captain; everyone else joins
directly (open team), by join request to the captain (closed team), or with
the team's winner card. See [Teams](user-guide/teams.md).

**I played for a different team tonight.**
Scan the check-in code again and pick the other team: the player table links
you to a team per night, not for good.

**The QR code says "Already Redeemed" or "Code Already Used".**
A point code counts once per team and once per player, and most codes only
once in total. Ask the quizmaster if you think it is a mistake.

**The winner card does not let me join any more.**
Cards work until the end of the day seven days after the quiz night and for up
to 12 players. After that, send a join request from the team page and ask a
captain to approve it.

**I sent a join request. How do I know it was approved?**
The team then shows up on your Dashboard and you are listed on the team page.
If nothing happens, ask a captain of the team to open the approve link from
their e-mail.

**Why am I not in the player table?**
Only players on a night's player list count (check-in, QR code, winner card
or the name on the quizmaster's form), and only for published nights. If you
hid yourself or set your points to private, you are left out of the public
table. See [Seasons & Player Table](user-guide/seasons-and-players.md).

**Can I show a different name than my username?**
Yes: set a **Display name** on your profile. Public tables then show it
instead of your username.

**How do I get the results on my phone?**
Switch on the **Mail after every quiz night** and, if your site offers it,
**Push notifications** on your profile. Members can also add a team pass to
Apple or Google Wallet from the team page. See
[App, Notifications & Wallet](user-guide/phone-app.md).

**Is there an app?**
LeagueLedger is a website you can install from the browser (**Install app**,
or *Add to Home Screen* on iPhone). Its scanner also works without a signal
and redeems the saved codes later.

**How do I switch the language?**
Click **DE** or **EN** in the top bar or the footer. Logged in, the choice is
saved in your profile and also used for your e-mails.

**How do I download or delete my data?**
On your profile: **Download my data** gives you everything as a JSON file,
**Delete Account** anonymises the account. See
[User Accounts](user-guide/user-accounts.md#your-data).

## For self-hosters

**How do I get the first admin account?**
Set `ADMIN_EMAIL` (and optionally `ADMIN_PASSWORD`, at least 12 characters)
before the first start. Without `ADMIN_PASSWORD` a random password is written
to the log once. See [User Management](administration/user-management.md#the-first-admin).

**The app refuses to start in production.**
Production needs a strong `SECRET_KEY` (at least 32 characters, not one of the
published example values). Generate one with
`python -c "import secrets; print(secrets.token_urlsafe(48))"`, or set
`LEAGUELEDGER_ENV=development` for local work. See [Configuration](getting-started/configuration.md).

**Can I use `docker-compose.yml` from the repository on my server?**
No. It is a development stack: the database lives in RAM and is gone after a
restart, demo users with known passwords are created, and uvicorn runs with
`--reload`. Use the published image with your own database; there is a
production compose example in [Docker Deployment](deployment/docker.md#example-production-composeyaml-with-postgresql).

**Printed QR codes or links in mails open the wrong website.**
Set `LEAGUELEDGER_BASE_URL` to your public address. Without it, point codes
use the address of the request that created them (behind a proxy often an
internal one) and mails use `http://localhost:8000`.

**Forms fail with "CSRF check failed", or a social login reports a wrong `redirect_uri`.**
Your reverse proxy must pass the original `Host` header and
`X-Forwarded-Proto`, and `LEAGUELEDGER_BASE_URL` must be the address people
use in the browser. See [Production Setup](deployment/production.md#reverse-proxy-and-https).

**Rate limits hit everybody at once.**
The app sees the proxy's IP instead of the client's. Set `FORWARDED_ALLOW_IPS`
to your proxy's address.

**Which databases are supported?**
PostgreSQL 14+ (recommended) and MySQL 8. `python -m app.migrate` runs the
Alembic migrations before the app starts (the Docker image does this
automatically). See [Database Migrations](development/database-migrations.md)
and [PostgreSQL & Replicas](deployment/postgresql.md).

**How do I know the app is up?**
`GET /livez` answers as long as the process runs; `GET /healthz` answers
`200` only when the migrations are done and the database answers. See
[Production Setup](deployment/production.md#health-checks).

**Do I need a cron job?**
For the mail and the push notification after the quiz night
(`python -m app.night_mail`, every 15 minutes) and for pruning the audit log
(`python -m app.admin_audit prune`, daily). Everything else runs inside the
web app. See [Night Mail](deployment/night-mail.md).

**Can I run more than one container?**
Yes, behind a load balancer on one shared database, with the same
`SECRET_KEY` and a shared upload volume. Run the scheduled jobs only once.
See [Scaling](deployment/scaling.md).

**Push notifications never arrive.**
Check that `VAPID_PUBLIC_KEY` and `VAPID_PRIVATE_KEY` are set in the web app
**and** in the night-mail job, that the site runs on `https`, and that the job
runs. "Results are out" is not sent between 23:00 and 08:00 or for nights
older than two days. See [Optional Features](deployment/optional-features.md#web-push-notifications).

**How do I update?**
Deploy the new image tag. Each container migrates the schema before it
serves; take a database backup first when the release contains a migration.
See [Docker Deployment](deployment/docker.md#updating).

**Is there a public API?**
Yes. Reading needs no key; an API key per league raises the rate limit and
allows a few writes (plan a night, create winner cards). See
[Public API v1 & API Keys](integrations/public-api.md) and the
[Integrations Overview](integrations/overview.md).

**Where do I report a bug?**
In the [GitHub issues](https://github.com/christianlouis/LeagueLedger/issues).
See also [Contributing](contributing.md).
