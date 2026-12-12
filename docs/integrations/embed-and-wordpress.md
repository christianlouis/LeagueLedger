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
| `limit` | 1–200 rows per table | 20 |
| `print` | `1` opens a print-friendly page and the print dialog | – |

The widget's Content-Security-Policy contains `frame-ancestors *` (and no
`X-Frame-Options`), so any site may frame it; every other LeagueLedger page sends
`frame-ancestors 'none'`. The policy is set centrally in
`app/security_headers.py` (`FRAMEABLE_PREFIXES`). The league admin page shows a
ready-to-copy snippet.

## 2. Public JSON

For new integrations use the [Public API v1](public-api.md) (more data, keys, writes).

* `GET /api/public/leagues` – active leagues (`name`, `slug`).
* `GET /api/public/leagues/<slug>/standings` – same parameters as the widget
  (except `view`/`print`). Returns `league`, `season`, `stage`, `from`, `to`,
  `is_halfway`, `placement_points`, `teams[]`, `players[]` and `seasons[]`.

Responses carry `Access-Control-Allow-Origin: *` (no credentials) and are
cacheable for 60 seconds.

## 3. WordPress plugin

Download the plugin from `/integrations/wordpress/leagueledger.zip` (also
linked on the league admin page), upload it under **Plugins → Add New →
Upload Plugin** and activate it. Then use the shortcode:

```
[leagueledger league="irish-rover"]
[leagueledger league="irish-rover" view="teams" stage="halfway"]
[leagueledger league="irish-rover" view="players" limit="10"]
[leagueledger league="irish-rover" mode="iframe" height="1200"]
```

`mode="table"` (default) renders plain HTML on the WordPress server from the
JSON API, cached for 5 minutes, so it fits the theme and is indexed by search
engines. `mode="iframe"` embeds the hosted widget. Source:
`integrations/wordpress/leagueledger/`.
