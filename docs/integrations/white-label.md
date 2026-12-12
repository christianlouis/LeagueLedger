# White label: the app in the pub's look

LeagueLedger steps into the background. Every pub is a tenant, and a player
who belongs to a pub sees the whole app as that pub's app: name, logo,
colours, fonts, start page, navigation and the installed app (PWA). The only
trace of LeagueLedger is a small "League and results by LeagueLedger" line in
the footer.

The code lives in `app/tenant.py`.

## Which pub a page belongs to

The first match wins:

1. **The pub's own domain** (see [Pub Showcase & Own Domains](pub-showcase.md)).
   On `quiz.your-pub.de` only that pub exists.
2. **A page of a pub**: its showcase `/pubs/<slug>`, one of its leagues
   `/leagues/<slug>`, a quiz night `/leaderboard/nights/<id>`, a check-in link
   or a QR code of one of its leagues. Opening such a page also makes the pub
   the visitor's *bubble* for the session.
3. **`?pub=<slug>`** on any link, for example on posters or from the pub's own
   domain (pages that need a login redirect to the main address with this
   parameter, so the login page keeps the pub's look).
4. **The bubble** stored in the session.
5. **The player's home pub** (`users.home_pub_id`). It is set the first time a
   logged-in player opens a page of a pub and can be changed under
   *Profile → Home pub*, which only offers pubs where the player's teams play.

`/?all=1` (the LeagueLedger link in the footer) leaves the bubble for the
session.

## What changes inside the bubble

| Area | Behaviour |
| --- | --- |
| Header and footer | Pub logo and app name; footer with address and the pub's Instagram, Facebook and website |
| Navigation | Home = the pub's showcase, *League table* = the pub's house league, Teams, Scan |
| `/` | Redirects to the pub's showcase |
| `/leaderboard`, `/teams` | Only the pub's own leagues; another pub's league cannot be selected |
| Colours and fonts | CSS tokens (`--kdq-*`) of the whole app are replaced per page |
| Title, favicon, theme colour | App name; icon made from the pub logo (`/pubs/<slug>/icon-<size>.png`) |
| Installed app | `/pubs/<slug>/manifest.webmanifest`: the pub's name, icon, colours and start page |
| Texts | "Install … as an app", "Teams are the heart of …" etc. use the app name |

Admin and quizmaster pages keep working the same, just in the pub's colours.

## Setting the look

Publicans and admins edit it on **Quizmaster → Pubs → Edit showcase**, section
*Your app's look*:

* **App name** (max. 40 characters), e.g. "Rover Quiz". Empty = the pub's name.
* **Header colour, button colour, background colour.** Every other colour
  (text, borders, hover, footer) is derived from these three. All pairs the
  templates use are checked against WCAG AA and corrected automatically, so a
  pub cannot make the app unreadable (the background always stays light).
* **Fonts**: one of the self-hosted font sets (SIL OFL, `app/static/fonts`):
  DM Serif Text + DM Sans (default), Oswald + Source Sans, Playfair Display +
  Lora, Space Grotesk, Oswald + DM Sans.

The **logo** is the venue logo from the venue page (the same one the share
images use).

Changes are visible immediately in the worker that saved them and within a
minute in all other workers (per-process cache, `tenant.CACHE_SECONDS`).

## Demo pubs

`python -m app.tools.seed_demo_pubs` creates three demo pubs with clearly
different looks (`/pubs/demo-crooked-anchor`, `/pubs/demo-goldener-hirsch`,
`/pubs/demo-pixel-and-pint`), each with a house league, a season, played and
planned nights and a news item. With `DEMO_PUBS_ENABLED=true` the app does the
same at every start (idempotent).

Demo pubs are marked `pubs.is_demo`:

* their leagues are left out of the public league lists (`/leaderboard`,
  `/teams`, `/api/public/leagues`),
* their pages carry `noindex`,
* they never become a player's home pub,
* the script refuses to touch any pub with the same slug that is not a demo pub.

`--remove` switches them off again (pub and league inactive, history kept).
