# Frequently Asked Questions

Short answers to questions that come up at the pub, behind the bar and on the
server. Each answer links to the page with the details.

## For quizmasters

**I entered the results, but the league table did not change.**
The night is probably still a draft. Only **published** nights count; open
the night via **Edit** on the quizmaster page and press **Publish results**.
Planned and cancelled nights never count either. See
[Quizmaster Results](user-guide/quizmaster.md).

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

**A winner card went to the wrong team.**
Use **Reset** next to the card on the quizmaster page. The card can then be
scanned again; memberships created with it stay. See
[QR Code Management](administration/qr-code-management.md#winner-cards).

**Can I cancel or move a planned night?**
Yes, in the season plan (`/quizmaster/schedule`), as long as nobody has
checked in and no tables are booked. See
[Event Management](administration/event-management.md#planning-the-season).

## For publicans

**How do I add a quizmaster for my venue?**
On **Manage &lt;venue&gt;** (`/quizmaster/venue`): add an existing account by
username or e-mail, or send an e-mail invitation to someone without an
account. You also hand out the extra rights there.

**How do I change the colours and logo on the winners image?**
Also on `/quizmaster/venue`. A PNG with a transparent background works best.
See [Winners Image](user-guide/share-images.md).

**Can I show the table on our own website?**
Yes: an iframe widget, public JSON and a WordPress plugin. See
[Website Embed, JSON & WordPress](integrations/embed-and-wordpress.md).

**Our league says it is paused.**
The pub's subscription has ended. Existing nights stay visible, but no new
nights can be planned or entered until the subscription is active again. See
[Pub subscription entitlements](integrations/entitlements.md).

## For players

**Do I need an account?**
Not to look at tables, night pages or pub pages. To check in, redeem a code
or join a team you need one; a social login is enough.

**My team is already on the score sheet. How do I get into it?**
Scan the check-in code on the table (or a winner card) and pick the team.
The first player of a team that nobody registered yet becomes its captain;
everyone else joins directly (open team), by join request to the captain
(closed team), or with the team's winner card.

**I played for a different team tonight.**
Scan the check-in code again and pick the other team: the player table links
you to a team per night, not for good.

**The QR code says "Already Redeemed" or "Code Already Used".**
A point code counts once per team and once per player, and most codes only
once in total. Ask the quizmaster if you think it is a mistake.

**The winner card does not let me join any more.**
Cards work until the end of the day seven days after the quiz night and for
up to 12 players. After that, ask your captain to add you.

**Why am I not in the player table?**
Only players on a night's player list count (check-in, QR code or the name on
the quizmaster's form). If your points are set to private, you are left out
of the public table. See [Seasons & Player Table](user-guide/seasons-and-players.md).

**How do I download or delete my data?**
On your profile: **Download my data** gives you everything as JSON, **Delete
Account** anonymises the account. See [User Management](administration/user-management.md#deactivating-or-deleting-an-account).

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

**Printed QR codes open the wrong website.**
Set `LEAGUELEDGER_BASE_URL` to your public address. Without it, point codes
fall back to `https://rover.leagueledger.net`.

**Which databases are supported?**
MySQL 8 and PostgreSQL. `python -m app.migrate` runs the Alembic migrations
before the app starts (the Docker image does this automatically). See
[Database Migrations](development/database-migrations.md) and
[PostgreSQL & Replicas](deployment/postgresql.md).

**Do I need a cron job?**
Only for optional features: the mail after the quiz night
(`python -m app.night_mail`) and pruning the audit log
(`python -m app.admin_audit prune`). See [Night Mail](deployment/night-mail.md).

**Is there a public API?**
Yes. Reading needs no key; an API key per league raises the rate limit and
allows a few writes (plan a night, create winner cards). See
[Public API v1 & API Keys](integrations/public-api.md).

**Where do I report a bug?**
In the [GitHub issues](https://github.com/christianlouis/LeagueLedger/issues).
See also [Contributing](contributing.md).
