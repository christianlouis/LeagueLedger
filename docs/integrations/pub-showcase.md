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

## Own domain

A pub can show its showcase under its own hostname, e.g.
`quiz.irish-rover.example`. LeagueLedger itself only maps the hostname to the
pub (`CustomDomainMiddleware` in `app/custom_domains.py`); DNS and the TLS
certificate for the pub's hostname have to be provided in front of the app.

### App settings

| Variable | Meaning |
| --- | --- |
| `CUSTOM_DOMAINS_ENABLED` | `1`/`true` switches the feature on. |
| `CUSTOM_DOMAIN_CNAME_TARGET` | Hostname the pubs point their CNAME at; shown in the editor. Default `pubs.leagueledger.net` (the hosted instance), so **self-hosters must set it**. |
| `CUSTOM_DOMAIN_PROXY_SECRET` | Shared secret for a forwarding proxy (see below). Without it the `X-LL-Pub-Host` header is ignored, so clients cannot pretend to come from a pub domain. |

### How a request reaches the app

The app recognises the pub's hostname in one of two ways:

1. **Directly in `Host`.** Your reverse proxy terminates TLS for the pub's
   hostname and passes `Host` through unchanged. Example with Caddy and
   on-demand certificates:

    ```caddy
    {
        on_demand_tls {
            ask https://quiz.example.org/healthz   # replace with your own allow-list check
        }
    }
    https:// {
        tls { on_demand }
        reverse_proxy 127.0.0.1:8000
    }
    ```

    The `ask` endpoint above accepts every hostname; in production point it at
    a check that only allows the pub domains you know.

2. **Through a forwarding proxy** that calls the main address and sends the
   original hostname in `X-LL-Pub-Host` plus `X-LL-Proxy-Secret` (equal to
   `CUSTOM_DOMAIN_PROXY_SECRET`). `integrations/cloudflare/custom-domain-worker.js`
   is such a proxy for Cloudflare for SaaS: custom hostnames on your zone
   (certificate via HTTP validation), the zone's fallback origin as CNAME
   target, and the Worker on the custom hostnames with the bindings `ORIGIN`
   (your main address) and `PROXY_SECRET`. This is how app.leagueledger.net runs.

### Steps for a pub

1. An admin enters the domain in the showcase editor (only subdomains: an
   apex domain cannot carry a CNAME). LeagueLedger's own hosts (the main
   address, the CNAME target and anything under `leagueledger.net`) are refused.
2. The pub creates `quiz.<pub-domain> CNAME <CUSTOM_DOMAIN_CNAME_TARGET>`.
3. Once the domain answers with a valid certificate, the admin ticks "Domain
   works" in the editor (a second save; changing the domain resets it). Only
   then do canonical URLs, captions and share images use the domain.

Check it from outside:

```bash
curl -sI https://quiz.irish-rover.example/            # 200, the showcase
curl -sI https://quiz.irish-rover.example/auth/login  # redirect to the main address
```

### What is served on a pub domain

On a pub domain `/` shows the showcase; the pub's own `/pubs/<slug>` and its
own leagues plus public read-only pages (night pages, team profiles, images,
static files, `/embed/`, `/api/public/`, `/healthz`, `/livez`) are served
under that domain, for `GET` and `HEAD` only. Other pubs' and leagues' pages
and every other path (login, quizmaster, admin, check-in, any `POST`)
redirect to the main address, so sessions, OAuth and CSRF checks only ever
run there. Such redirects carry `?pub=<slug>`, so the main address keeps
showing the pub's look (see [White Label](white-label.md)). Unknown hosts are
left alone. The domain list is cached per process for 60 seconds.

## Showcase on the pub's own website

`/embed/pubs/<slug>` is the showcase for an `<iframe>` on the pub's own site
(any CMS). It reads no session (no edit links), may be framed by any site (the
`/embed/` prefix in `app/security_headers.py`), opens links in a new tab and is
`noindex` (the canonical stays `/pubs/<slug>`). Options: `hero=0` hides the pub
header, `social=1` adds the Instagram/Facebook block (off by default), `lang=en|de`.
The page posts `{type: "leagueledger:height", height}` to its parent so the frame
can grow to the content; the WordPress plugin (`[leagueledger pub="<slug>"]`) and
the HTML snippet on the showcase editor listen for it, checking the origin.
