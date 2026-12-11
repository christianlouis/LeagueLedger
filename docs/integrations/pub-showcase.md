# Pub showcase, social media posts and own domains

Every active pub has a public showcase page: `/pubs/<slug>`. It is the shop
window of the pub's quiz:

- next quiz night with weekday, date, time, address and (optional) quizmaster,
  further dates and an ICS link,
- the latest winners (share image) and the league table of the pub's house league,
- links to Instagram, Facebook and the pub's website,
- selected Instagram/Facebook posts and the Facebook page timeline.

Publicans (pub publicans, venue publicans) and admins edit it at
`/quizmaster/pubs/<id>/edit`. Colours and logo come from the venue brand
(`/quizmaster/venue`), dates from the season plan (`/quizmaster/schedule`,
which now also takes an optional, public quizmaster name per night).

## Instagram and Facebook without API keys

- **Posts**: the publican pastes links to single posts. They are embedded via
  the networks' public post embeds (`instagram.com/p/<code>/embed/captioned/`,
  `facebook.com/plugins/post.php`). No token, no app review.
- **Facebook page**: the page plugin (`facebook.com/plugins/page.php`) shows the
  page's timeline. No token.
- **Instagram profile**: Instagram's own profile embed
  (`instagram.com/<handle>/embed/`) shows the profile header and the latest
  posts, e.g. the pub's event posters. No token; the profile must be public
  and allow embedding. A custom-styled feed would need the Instagram API with a
  Meta app and a token per pub (not built).
- **News**: short items (title, optional text, shown from/until) at the top of
  the showcase, managed by publicans and admins in the editor.

GDPR: no request goes to Meta before the visitor clicks "load posts". The choice
can be remembered in the browser (`localStorage`). The CSP allows frames only
from `www.instagram.com` and `www.facebook.com`.

## Social media kit

`/quizmaster/pubs/<id>/social` (publicans and the pub's quizmasters):

- **Winners post**: square and story image of a night plus a ready caption
  (DE/EN) with medals, points, the next date, the showcase link and hashtags.
- **Announcement**: `/pubs/<slug>/next-{square|story}.png?event=<id>` renders
  the next planned night (weekday, date, time, venue, address, quizmaster) in
  the pub's look, plus a caption.

Images are rendered with Pillow from the data (no AI image model): names,
dates and times must be exact.

## Own domain (`quiz.<pub>.tld`)

1. An admin enters the domain on the showcase editor (only subdomains: an apex
   domain cannot carry a CNAME).
2. The pub creates `quiz.<pub>.tld CNAME pubs.leagueledger.net`.
3. Cloudflare for SaaS on the `leagueledger.net` zone: a custom hostname for
   the domain (certificate via HTTP validation), fallback origin
   `pubs.leagueledger.net`, and the Worker in
   `integrations/cloudflare/custom-domain-worker.js` on the custom hostnames.
   The Worker forwards to `app.leagueledger.net` with `X-LL-Pub-Host`.
4. App settings: `CUSTOM_DOMAINS_ENABLED=1`, `CUSTOM_DOMAIN_PROXY_SECRET`
   (required for the Worker: same value as its `PROXY_SECRET`; without it
   `X-LL-Pub-Host` is ignored so clients cannot spoof a pub domain), optional
   `CUSTOM_DOMAIN_CNAME_TARGET` (default `pubs.leagueledger.net`).
5. Once the domain answers with a valid certificate, the admin ticks "Domain
   works" in the editor (a second save; changing the domain resets it). Only
   then do canonical URLs, captions and share images use the domain.

On a pub domain `/` shows the showcase; the pub's own `/pubs/<slug>` and its
own leagues plus public read-only pages (nights, teams, images, static files)
are served under that domain. Other pubs' and leagues' pages and every other
path (login, quizmaster, admin, check-in, any POST) redirect to the main
address. Unknown hosts are left alone. LeagueLedger's own hosts
(`*.leagueledger.net`) cannot be entered as a pub domain. The domain list is
cached per process for 60 seconds.

## Showcase on the pub's own website

`/embed/pubs/<slug>` is the showcase for an `<iframe>` on the pub's own site
(any CMS). It reads no session (no edit links), may be framed by any site (the
`/embed/` prefix in `app/security_headers.py`), opens links in a new tab and is
`noindex` (the canonical stays `/pubs/<slug>`). Options: `hero=0` hides the pub
header, `social=1` adds the Instagram/Facebook block (off by default), `lang=en|de`.
The page posts `{type: "leagueledger:height", height}` to its parent so the frame
can grow to the content; the WordPress plugin (`[leagueledger pub="<slug>"]`) and
the HTML snippet on the showcase editor listen for it, checking the origin.
