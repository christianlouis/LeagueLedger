# Website embed, public JSON and WordPress

Pubs can show their league table on their own website. All three options are
read-only and anonymous.

## 1. iframe widget

```html
<iframe src="https://app.leagueledger.net/embed/leagues/irish-rover?view=both"
        style="width:100%;height:900px;border:0" loading="lazy" title="Quiz league"></iframe>
```

Query parameters:

| Parameter | Values | Default |
|-----------|--------|---------|
| `view` | `teams`, `players`, `both` | `both` |
| `season` | season id, `current`, `all`, `month`, `week` | `current` |
| `stage` | `full`, `halfway` | `full` |
| `venue` | venue name (multi-venue leagues) | all venues |
| `limit` | 1–200 rows per table | 20 (no limit with `print=1`) |
| `print` | `1` opens a print-friendly page and the print dialog | – |

The widget's Content-Security-Policy contains `frame-ancestors *` (and no
`X-Frame-Options`), so any site may frame it; every other LeagueLedger page sends
`frame-ancestors 'none'`. The policy is set centrally in
`app/security_headers.py` (`FRAMEABLE_PREFIXES`). The league admin page shows a
ready-to-copy snippet.

## 2. Public JSON

For new integrations use the [Public API v1](public-api.md) (more data, keys, writes).

* `GET /api/public/leagues` – active leagues (`{"leagues": [{"name", "slug"}]}`).
* `GET /api/public/leagues/<slug>/standings` – same parameters as the widget
  (except `view`/`print`; `limit` defaults to 200). Returns `league`, `season`,
  `stage`, `from`, `to`, `is_halfway`, `placement_points`, `teams[]`,
  `players[]`, `seasons[]`, `next_nights[]` (up to 5 planned nights) and
  `calendar_url`. An unknown league answers `404 {"error": "unknown_league"}`.

```bash
curl -s "https://app.leagueledger.net/api/public/leagues/irish-rover/standings?season=current&limit=10"
```

Responses carry `Access-Control-Allow-Origin: *` (no credentials) and are
cacheable for 60 seconds.

## 3. WordPress plugin

Download the plugin from `/integrations/wordpress/leagueledger.zip` on your
instance (also linked on the league admin page), upload it under **Plugins →
Add New → Upload Plugin** and activate it. The zip is built on the fly from
`integrations/wordpress/leagueledger/` in the repository. Then use the
shortcode, either for a league table:

```
[leagueledger league="irish-rover"]
[leagueledger league="irish-rover" view="teams" stage="halfway"]
[leagueledger league="irish-rover" view="players" limit="10"]
[leagueledger league="irish-rover" mode="iframe" height="1200"]
```

| Attribute | Values | Default |
| --- | --- | --- |
| `league` | league slug | – |
| `view` | `teams`, `players`, `both` | `both` |
| `season` | season id, `current`, `all` | `current` |
| `stage` | `full`, `halfway` | `full` |
| `limit` | rows per table, 1–200 | `20` |
| `mode` | `table`, `iframe` | `table` |
| `height` | iframe height in px (`mode="iframe"`) | `900` |
| `server` | base URL of the LeagueLedger instance | `https://app.leagueledger.net` |

`mode="table"` (default) renders plain HTML on the WordPress server from the
public JSON above, cached for 5 minutes (WordPress transients), so it fits
the theme and is indexed by search engines. `mode="iframe"` embeds the hosted
widget.

or for the whole pub showcase (next dates, news, winners, table) as a
self-sizing iframe of `/embed/pubs/<slug>`:

```
[leagueledger pub="irish-rover"]
[leagueledger pub="irish-rover" hero="no" social="yes" lang="en"]
```

`hero` (default `yes`) shows the pub's header, `social` (default `no`) the
Instagram/Facebook block, `lang` forces `en` or `de`.

**Self-hosted instances:** any post author can write a shortcode, so the
plugin only talks to allowed hosts. `server="https://quiz.example.org"` works
only after the site adds the host with a filter, e.g. in the theme's
`functions.php`:

```php
add_filter('leagueledger_allowed_hosts', function ($hosts) {
    $hosts[] = 'quiz.example.org';
    return $hosts;
});
```

Only `https` origins without port or path are accepted; anything else falls
back to `https://app.leagueledger.net`.
