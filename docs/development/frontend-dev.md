# Frontend Development

The frontend is server-rendered HTML: Jinja2 templates, a prebuilt Tailwind
stylesheet and a few small vanilla JavaScript files. There is no SPA, no
bundler and no Node at runtime. Node is only needed to rebuild the CSS.

## Layout

| Path | What |
| --- | --- |
| `app/templates/` | Jinja2 templates. `base.html` is the layout; feature folders (`admin/`, `auth/`, `quizmaster/`, `teams/`, `checkin/`, `qr/`, `mcp/`, …) hold the pages |
| `app/templates/partials/` | Reusable pieces (language switcher, PWA banners, team picker, invitations, night-mail opt-in) |
| `app/templates/email/` | HTML (and plain-text) mail templates |
| `app/templates/embed/` | `standings.html`, the league-table iframe widget (`/embed/leagues/{slug}`); the pub embed (`/embed/pubs/{slug}`) renders `pub.html` in embed mode |
| `app/static/css/` | `tailwind.min.css` (generated, committed), `styles.css` (design tokens and hand-written CSS), `tv.css` (TV view) |
| `app/static/src/tailwind.css` | Input file for the Tailwind build |
| `app/static/js/` | `main.js` (shared behaviour), `pwa.js`, `sw.js`, `qr-scan.js`, `score-sheet-scan.js`, `league-scoring.js`, `tv.js` |
| `app/static/vendor/` | Self-hosted third-party assets (html5-qrcode, Chart.js, Font Awesome), see `VENDOR.md` there |
| `app/static/fonts/` | DM Sans and DM Serif Text (OFL) |
| `tailwind.config.js` | Tailwind configuration |

## Templates

Views render templates through the shared instance in
`app/templates_config.py`:

```python
from ..templates_config import templates

return templates.TemplateResponse("league.html", {"request": request, "league": league})
```

Always use this instance, never a fresh `Jinja2Templates`: it registers the
globals the templates depend on (and supports the older
`TemplateResponse(name, context)` call style used across the views).

| Global | Use |
| --- | --- |
| `_("Text")` | Translate a string, see [Translations](#translations-i18n) |
| `current_language()` | `de` or `en`, for `<html lang>` and the switcher |
| `static_url('css/styles.css')` | URL of a static file with a content hash (`?v=…`), so caches pick up a new file right after a deploy |
| `csp_nonce()` | Nonce for inline `<script>` / `<style>` blocks |
| `now()` | Current time |

Pages extend `base.html` and fill the blocks `content`, `extra_head` and
`extra_scripts`. The logged-in user is available as `request.state.user`
(`None` for visitors), set by a middleware in `app/main.py`.

## Content Security Policy

`app/security_headers.py` sends a strict CSP on every response:

* Scripts and styles only from the app's own origin. Nothing is loaded from a
  CDN; new third-party files go into `app/static/vendor/<package>/<version>/`
  and get an entry in `VENDOR.md`.
* Inline `<script>` and `<style>` blocks need the nonce:
  `<script nonce="{{ csp_nonce() }}">`.
* **No inline event handlers** (`onclick="…"`). Use the data attributes that
  `main.js` handles instead: `data-confirm="Sure?"` on a form, link or button,
  `data-autosubmit` on a select or input, `data-print`, `data-copy-target`,
  `data-select-on-click`, `data-modal-target` / `data-modal-close`,
  `data-tooltip`, or `addEventListener` in a nonced block.
* `style="…"` attributes are allowed (`style-src-attr 'unsafe-inline'`), for
  example for league brand colours; `<style>` blocks still need the nonce.
* Images may come from `https:` (profile pictures of OAuth providers),
  `data:` and `blob:` (QR codes, scanner snapshots).
* Frames: only the app itself plus Instagram and Facebook, and those social
  embeds load only after a click (`data-embed-*` in `main.js`).
* Forms may only post to the app itself (`form-action 'self'`; the MCP
  consent page adds the client's redirect origin for that one response).
* Only `/embed/…` pages may be shown in a frame on other sites; every other
  page sends `frame-ancestors 'none'` and `X-Frame-Options: DENY`.

`tests/unit/test_security_headers.py` checks the policy and scans the
templates for inline handlers.

## Tailwind CSS

`app/static/css/tailwind.min.css` is prebuilt and committed. After adding or
changing Tailwind classes in templates or JavaScript, rebuild it:

```bash
./scripts/build-css.sh   # needs Node (npx); pins Tailwind 3.4
```

and commit the regenerated file. CI (job `tailwind-css`) rebuilds the
stylesheet and fails if the committed file differs.

Colours come from CSS variables in `app/static/css/styles.css` (`:root`,
`--kdq-*-rgb`). `tailwind.config.js` maps them to the `kdq-*` colour names
(`bg-kdq-forest`, `text-kdq-ink`, …) and also maps the older names
(`irish-green`, `golden-ale`, …) and Tailwind's `gray` scale onto the same
tokens. Prefer the `kdq-*` names in new templates.

## Translations (i18n)

The UI is German by default with a complete English translation
(`app/i18n/`):

* Templates call `{{ _("English source text") }}`; Python code calls
  `app.i18n.translate(message, lang)`. Placeholders use `%(name)s`:
  `{{ _("%(count)s teams", count=n) }}`.
* Translations live in `app/i18n/locales/de/LC_MESSAGES/messages.po` and
  `…/en/…/messages.po`. The app reads the `.po` files directly (via Babel), so
  no compiled `.mo` files are needed. Restart the app after editing them.
* Language choice, in order: `?lang=` parameter, the session, the user's
  stored preference, a pub's lead language on its own pages, the browser's
  `Accept-Language` (English if it names neither language), then German.
* Mails use the recipient's stored language, else the language of the
  request that triggers them (`mail_language`).

Translations are edited by hand. Add a `msgid` with the English source text
and the German `msgstr` to the German catalog. The English catalog needs an
entry only where the English text should differ from the `msgid`.
`scripts/compile_translations.py` (a `pybabel extract`/`update` wrapper using
`babel.cfg` in the repository root) can list the strings of all templates, but
it rewrites the whole catalogs and is not part of the usual workflow.

`tests/unit/test_i18n_complete.py` fails when a template string has no German
translation, when a `%(…)s` placeholder is lost in translation, or when the
German text uses the formal "Sie" (the UI speaks "du"). So for every new
`_()` string, add a `msgid`/`msgstr` pair to the German catalog.

## Progressive Web App

The app is installable (`app/views/pwa.py`, `app/static/js/pwa.js`):

* `/manifest.webmanifest` is generated per language; in a pub's bubble the
  page links `/pubs/<slug>/manifest.webmanifest` instead (the pub's app, see
  [White Label](../integrations/white-label.md)).
* Colours and fonts are CSS tokens (`--kdq-*-rgb`, `--kdq-serif`, `--kdq-sans`
  in `static/css/styles.css`); Tailwind's `font-sans`/`font-serif` read the
  tokens, and `partials/tenant_theme.html` overrides them per pub.
* `/sw.js` is served from the site root (so its scope is the whole site) and
  built from `app/static/js/sw.js`: the precache list and a version hash are
  filled in, so every deploy that changes a precached file installs a new
  cache.
* Pages always come from the network. Only when offline does the worker answer
  with `/offline` or `/offline/scan`, which are rendered without a user. No
  personal page is ever cached (phones are often shared in a pub).
* QR codes scanned offline are queued in `localStorage` and offered again once
  the device is back online.
* Web Push (`/push/…`) is optional and only shown when VAPID keys are set.

If you add a static file that the offline pages need, add it to
`PRECACHE_STATIC` in `app/views/pwa.py`.

## Working locally

Run the app with `--reload` (the compose file does that) and edit templates,
CSS and JS directly; Jinja picks up changed templates automatically. Static
URLs carry a content hash that is computed once per process, and `--reload`
only watches Python files, so restart the app after changing a static file or
a `.po` catalog to get fresh URLs and translations. See
[Backend Development](backend-dev.md) for running the app and
[Testing](testing.md) for the template-related tests.
