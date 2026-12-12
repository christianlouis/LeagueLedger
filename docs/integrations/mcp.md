# MCP server (AI assistants)

LeagueLedger is a [Model Context Protocol](https://modelcontextprotocol.io)
server (#178): Claude and other MCP clients can read tables and stats, plan
quiz nights and create winner cards with your rights, and nothing more.

* Endpoint: `https://<your LeagueLedger>/mcp` (streamable HTTP, JSON
  responses, stateless: every request stands alone, any replica answers).
* Authentication: a personal API token from **Profile → API tokens**, sent as
  `Authorization: Bearer llp_…`. A token is required.
* Every tool calls the same code as the [public API](public-api.md): the
  token's scope (`read` / `read,write`), its optional league and your roles
  (quizmaster, publican, admin per league and venue) apply exactly as there,
  and MCP calls count against the token's rate limit.

Use a *read-only* token unless the assistant should plan nights, and pin it to
your league if you only run one.

## Tools

| Tool | Scope | What it does |
|---|---|---|
| `whoami` | read | account name, token name, scopes, pinned league |
| `list_leagues` | read | leagues the token can see (slug, name, pub, URL) |
| `league_table` | read | team and player table; `season`, `timeframe`, `venue`, `halfway`, `limit` |
| `list_teams` | read | teams of a league (to find a `team_id`) |
| `team_stats` | read | standing, record (nights, wins, average) and recent nights of a team |
| `list_quiz_nights` | read | nights of a league by `status` (`published`, `planned`; `draft`, `cancelled` only for your venues) |
| `quiz_night` | read | one night with results |
| `create_quiz_night` | write | announce a night (status `planned`) at a venue you run |
| `generate_winner_cards` | write | the QR codes of a night's winner cards (created once), with redeem URLs |

Errors come back as tool errors with the same codes as the REST API, e.g.
`forbidden`, `insufficient_scope`, `league_not_in_token_scope`,
`unknown_night`.

## Claude Code

```bash
claude mcp add --transport http leagueledger https://leagueledger.example/mcp \
  --header "Authorization: Bearer llp_your_token"
```

or in a project's `.mcp.json` (keep the token in an environment variable):

```json
{
  "mcpServers": {
    "leagueledger": {
      "type": "http",
      "url": "https://leagueledger.example/mcp",
      "headers": {"Authorization": "Bearer ${LEAGUELEDGER_TOKEN}"}
    }
  }
}
```

## Claude Desktop

Claude Desktop starts local servers from `claude_desktop_config.json`
(Settings → Developer → Edit config). The `mcp-remote` bridge forwards to the
HTTP endpoint with your token:

```json
{
  "mcpServers": {
    "leagueledger": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "https://leagueledger.example/mcp",
               "--header", "Authorization:${AUTH_HEADER}"],
      "env": {"AUTH_HEADER": "Bearer llp_your_token"}
    }
  }
}
```

Restart Claude Desktop, then ask e.g. *"Wie steht die Tabelle der Irish-Rover-Liga?"*
or *"Plane für den 15. Januar um 19:30 ein Pub Quiz im Irish Rover."*

## Testing by hand

```bash
curl -s https://leagueledger.example/mcp \
  -H "Authorization: Bearer $LEAGUELEDGER_TOKEN" \
  -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"list_leagues","arguments":{}}}'
```

## Operations

* Built on the official `mcp` Python SDK (pinned in `requirements.txt`).
* No sessions or server-sent event streams are kept: nothing to share between
  the replicas, nothing to clean up. `GET /mcp` (SSE stream) is not offered.
* Requests over 64 KB are refused (`413`).
