=== LeagueLedger Pub Quiz ===
Stable tag: 1.1.0
Requires at least: 5.8
Requires PHP: 7.4

Shows a pub's LeagueLedger quiz showcase (next dates, news, latest winners, league table)
or just the league table (teams and the individual player table) on a WordPress site.

== Installation ==
1. Zip this folder (leagueledger/) and upload it under Plugins > Add New > Upload Plugin, then activate it.
2. Put a shortcode on any page, e.g. a "Pub Quiz" page:

   [leagueledger pub="irish-rover"]      the whole quiz showcase
   [leagueledger league="irish-rover"]   only the league table

== Showcase options (pub="...") ==
* pub     - pub slug (the end of the pub's LeagueLedger address /pubs/<slug>)
* hero    - yes (default) or no: the pub's header with logo and links
* social  - no (default) or yes: the Instagram/Facebook block
* lang    - en or de (default: the visitor's browser language)
The showcase is an iframe that adjusts its height to the content by itself.

  [leagueledger pub="irish-rover" hero="no"]

== League table options (league="...") ==
* league  - league slug (required). It is shown on the league's admin page in LeagueLedger.
* view    - teams, players or both (default both)
* season  - season id, current or all (default current)
* stage   - full or halfway (default full); halfway shows the halfway standings
* limit   - rows per table (default 20)
* mode    - table (default, server-side HTML, cached 5 minutes) or iframe
* height  - iframe height in pixels (mode="iframe" only, default 900)
* server  - LeagueLedger base URL (default https://app.leagueledger.net). Only
            hosts allowed via the 'leagueledger_allowed_hosts' filter are used;
            anything else falls back to the default, so post authors cannot make
            your site fetch arbitrary URLs.

Examples:
  [leagueledger league="irish-rover" view="teams" stage="halfway"]
  [leagueledger league="irish-rover" view="players" limit="10"]
  [leagueledger league="irish-rover" mode="iframe" height="1200"]

No plugin? Paste the iframe from the league's admin page into a "Custom HTML" block instead.
