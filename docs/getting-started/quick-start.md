# Quick Start

This walks you from a fresh checkout to a first published quiz night on your
own machine, using the development stack in `docker-compose.yml`. For a server,
read [Docker Deployment](../deployment/docker.md) afterwards.

## 1. Start the stack

You need Docker with Compose. In the repository root, create a `.env` file with
your first admin account (Compose reads it for the `${...}` values):

```bash
ADMIN_EMAIL=you@example.org
ADMIN_PASSWORD=choose-at-least-12-characters
```

Then start everything:

```bash
docker compose up --build
```

The stack contains:

| Service | Address on your machine | Purpose |
|---|---|---|
| `app` | port 8000 | LeagueLedger, with `--reload` (code changes apply at once) |
| `db` | port 3306 | MySQL 8, stored in RAM: **all data is lost when the container stops** |
| `mailpit` | port 8025 (web UI), 1025 (SMTP) | Catches every e-mail the app sends |
| `phpmyadmin` | port 8001 | Database browser |

Before uvicorn starts, the container runs `python -m app.migrate` to create the
tables. Open `http://localhost:8000` in your browser.

The compose file sets `LEAGUELEDGER_ENV=development` (a random session key is
fine locally) and `LEAGUELEDGER_SEED_DEMO=true`, so demo users and teams with
well-known passwords are created. Never use these settings on a server; see
[Configuration](configuration.md).

## 2. Sign in as admin

On the first start, with no admin in the database, LeagueLedger creates the
account from `ADMIN_EMAIL`/`ADMIN_PASSWORD`. Log in at `/auth/login` with the
e-mail address (or the username, which defaults to the part before the `@`)
and the password.

!!! note "Forgot to set `ADMIN_PASSWORD`?"
    The app then generates a password and prints it **once** in the log:
    `docker compose logs app`. If you registered normally instead, an account
    whose e-mail equals `ADMIN_EMAIL` can claim admin rights once at `/setup`
    after verifying its e-mail address (the verification mail is in Mailpit).

As admin you see the **Admin** entry in the user menu (`/admin`).

## 3. Create a pub and its league

The quickest way is the setup wizard at `/quizmaster/setup` (also linked as
**Setup wizard** under **Admin → Pubs**). Only admins create new pubs; the
wizard then walks through the steps in order and remembers your progress:

1. **Pub data**: name, city and website.
2. **Publican**: invite the landlord by e-mail or WhatsApp link (optional; the
   publican can continue the setup alone).
3. **League and points**: name of the league and league points per place,
   e.g. `10, 8, 6, 5, 4, 3, 2, 1` (the last value applies to every lower place).
4. **Colours and logo** for the league page, TV page and winners image.
5. **Season**: start, end and an optional halfway date.
6. **Quizmasters**: invite the people who enter results.
7. **QR poster**: print the permanent check-in code for the tables.
8. **Trial night**: try the result form without touching the real tables.

Alternatively an admin creates a league directly under **Admin → Leagues**
(`/admin/leagues`), see [League Management](../administration/league-management.md).

## 4. Plan the season (optional)

Under **Quizmaster → Season plan** (`/quizmaster/schedule`) create a series of
dates, for example every 14 days at 19:00 until the end of the year. Planned
nights appear on the league page, the pub page and in the league's calendar
feed. See [Quiz nights & schedule](../user-guide/events.md).

## 5. Enter the first quiz night

After the quiz, open **Quizmaster → Enter results** (`/quizmaster/results/new`):

1. Check league, venue, name and date.
2. Type each team's name and quiz points (and the round points if the league
   has rounds on the score sheet). Placements and league points are calculated
   for you.
3. **Save as draft** to check it privately, then **Publish results**.

The night now shows up at `/leaderboard/nights/<id>`, in the league table at
`/leagues/<slug>` and on the TV page `/leagues/<slug>/tv`. Details:
[Quizmaster Results](../user-guide/quizmaster.md) and
[Leaderboard](../user-guide/leaderboard.md).

## 6. Try it as a player

Register a second account at `/auth/register`, open the verification link from
Mailpit and log in. Scan (or open) the check-in poster link to put yourself on
tonight's team; see [Seasons & Player Table](../user-guide/seasons-and-players.md).

## Stopping and resetting

`docker compose down` stops the stack. Because the database lives in RAM, the
next `up` starts empty and creates the admin again.

## Next steps

- [Configuration](configuration.md): every environment variable
- [Social Login](../integrations/social-login.md) and [Email Service](../integrations/email-service.md)
- [Roles and Permissions](../administration/roles-and-permissions.md): admins, publicans, quizmasters
