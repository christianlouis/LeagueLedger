# Vendored third-party assets

Every third-party script, stylesheet and font is served from our own origin so
the Content-Security-Policy (`app/security_headers.py`) can stay at
`script-src 'self'` / `style-src 'self'`. Nothing is loaded from a CDN.

Files were taken unmodified from the npm registry tarballs
(`https://registry.npmjs.org/<pkg>/-/<pkg>-<version>.tgz`, tarball sha512
checked against the registry's `dist.integrity`), not from unpkg/jsdelivr.
The version is part of the path, so an update is also a cache-bust.

| Package | Version | File (in tarball) | Served from |
|---------|---------|-------------------|-------------|
| `html5-qrcode` (Apache-2.0) | 2.3.8 | `html5-qrcode.min.js` | `vendor/html5-qrcode/2.3.8/` |
| `chart.js` (MIT) | 4.6.3 | `dist/chart.umd.min.js` | `vendor/chart.js/4.6.3/` |
| `@fortawesome/fontawesome-free` (CSS: MIT, fonts: OFL-1.1, icons: CC BY 4.0) | 6.7.2 | `css/all.min.css`, `webfonts/*.woff2`, `webfonts/*.ttf` | `vendor/fontawesome-free/6.7.2/` |

Tarball integrity (npm `dist.integrity`):

```
html5-qrcode-2.3.8.tgz                  sha512-jsr4vafJhwoLVEDW3n1KvPnCCXWaQfRng0/EEYk1vNcQGcG/htAdhJX0be8YyqMoSz7+hZvOZSTAepsabiuhiQ==
chart.js-4.6.3.tgz                      sha512-KbF9XJ3USE/eqhh5yNJh5fNIu/yDtVabYaNk2SueG86wpmN4XPAp+EAiOsTMQWdvnhUEDfvqd3RJuM37cWEKXg==
fontawesome-free-6.7.2.tgz              sha512-JUOtgFW6k9u4Y+xeIaEiLr3+cjoUPiAuLXoyKOJSia6Duzb7pq+A76P9ZdPDoAoxHdHzq6gE9/jKBGXlZT8FbA==
```

File checksums (`sha256sum`, run from `app/static/vendor/`):

```
aa7281a46b2bee72d57d87f710ff7d4e085b6c44681b0eb79556dd2513c96ea8  chart.js/4.6.3/chart.umd.min.js
41a84aa2caba645f966a18d9c2056b73e6d3a81d80bc0046bc0011a2634d4cce  chart.js/4.6.3/LICENSE.md
660b12437b1d747e3e68b8be0685c08cb728140110ad213f167b14b66f8b1d8e  html5-qrcode/2.3.8/html5-qrcode.min.js
306bc450da41244fefb92fec6fba30f27afb9d9b0eaa72b96372c23e2338c612  html5-qrcode/2.3.8/LICENSE
74005d7c17d4a02f2f25404ec0655d9bc2fdaa53166874c87d7b7eec69d9088a  fontawesome-free/6.7.2/css/all.min.css
9b914eae88817d63b576eab5aafde7068c7a1abae125d7cdfb034f1da43a9afc  fontawesome-free/6.7.2/LICENSE.txt
808443ae6c8204395add8543da8a90a60b9376fb0f87ed8e8ea37d109596d805  fontawesome-free/6.7.2/webfonts/fa-brands-400.ttf
d7236a19bf23cbb2027280e8f51dc99d6c45976a2ed60de73382b034b18a2b68  fontawesome-free/6.7.2/webfonts/fa-brands-400.woff2
54cf6086f7bb21f9d072ad494a19b4681fa516dd0a14cee52da01d3651a913a3  fontawesome-free/6.7.2/webfonts/fa-regular-400.ttf
e3456d1283b9d75337a773dfd147bf908fd02c01b4bf48576d8603a69b13cbe5  fontawesome-free/6.7.2/webfonts/fa-regular-400.woff2
d2f0593540b0e33ba6de255a54f272d466e31144806956bea8cfdbf7edffc9bd  fontawesome-free/6.7.2/webfonts/fa-solid-900.ttf
aa75998623a391e61c6901794ace832e3ecdd288b56d608f21bea0411acc0b8e  fontawesome-free/6.7.2/webfonts/fa-solid-900.woff2
30f6abf6baa425825828793d6dfad1fb63765d0e5abaa7af6feafb9bfcece5a0  fontawesome-free/6.7.2/webfonts/fa-v4compatibility.ttf
0ce9033c69dc714f5f45ef9bf17d55e4c46bcdfad6799a4e92b38e7781bf86bd  fontawesome-free/6.7.2/webfonts/fa-v4compatibility.woff2
```

Notes:

* Font Awesome replaces the former `6.0.0-beta3` CDN copy with the latest 6.x
  release; every `fa-*` class used in the templates exists in 6.7.2.
* `chart.umd.min.js` ends with a `sourceMappingURL` comment; the `.map` file is
  not vendored (only fetched by open devtools, a harmless 404).

## Tailwind CSS

Not vendored as a script: the former `cdn.tailwindcss.com` runtime compiler is
replaced by a prebuilt stylesheet, `app/static/css/tailwind.min.css`, generated
by `tailwindcss@3.4.19` from `tailwind.config.js` (theme formerly inline in
`base.html`), scanning `app/templates/**/*.html` and `app/static/js/**/*.js`.

Regenerate after adding/changing Tailwind classes, and commit the result:

```
scripts/build-css.sh
```

Only that script needs Node (`npx`); the Docker image and runtime do not. CI
(`tailwind-css` job) fails when the committed CSS is stale. Build class names
from whole strings (`'bg-green-100'`), never by concatenation (`'bg-' + c`),
or the scanner will not see them.

## Updating a package

1. Download the tarball from registry.npmjs.org and check its sha512 against
   `npm view <pkg>@<version> dist.integrity`.
2. Copy the files into a new `vendor/<pkg>/<version>/` folder, update the
   template reference, delete the old folder.
3. Update the tables and checksums above.
