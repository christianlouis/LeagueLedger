# MCP server

LeagueLedger speaks the [Model Context Protocol](https://modelcontextprotocol.io) at
`https://<host>/mcp`, so assistants such as Claude can read league tables and,
with permission, manage quiz nights (#178).

## Switch it on

| Variable | Meaning |
| --- | --- |
| `MCP_ENABLED` | `true` turns on `/mcp`, the OAuth endpoints under `/oauth` and the pages `/mcp/consent` and `/mcp/connections`. Off by default. |
| `LEAGUELEDGER_BASE_URL` | Public base URL; issuer is `<base>/oauth`, resource `<base>/mcp`. Must be `https`. |
| `SECRET_KEY` | Also signs pending consent requests and derives the OAuth client secrets. Rotating it disconnects every app. |

Database tables `mcp_oauth_clients`, `mcp_oauth_codes`, `mcp_oauth_grants`
come with Alembic revision `0018_mcp_oauth`.

Check that it is on:

```bash
curl -s https://quiz.example.org/.well-known/oauth-protected-resource/mcp
curl -s https://quiz.example.org/.well-known/oauth-authorization-server/oauth
curl -si -X POST https://quiz.example.org/mcp | head -1   # 401 without a token
```

The MCP and OAuth paths bypass the session cookie, the CSRF origin check and
the app's CORS settings; they use bearer tokens and bring their own CORS
handling. A reverse proxy must pass the `Authorization` header through.

## Connect Claude

Add a custom connector with the URL `https://app.leagueledger.net/mcp`. Claude
registers itself (Dynamic Client Registration), sends you to LeagueLedger,
you sign in as usual (password, Google, Apple or Authentik) and allow the
connection. Untick "change data" to give a read-only connection.

Every user sees and disconnects their apps at **/mcp/connections**.

## How access works

* OAuth 2.1 with PKCE (S256 only), Dynamic Client Registration (RFC 7591),
  token revocation (RFC 7009), metadata per RFC 8414 (at
  `/.well-known/oauth-authorization-server/oauth` and, for lenient clients,
  `/.well-known/oauth-authorization-server`) and RFC 9728
  (`/.well-known/oauth-protected-resource/mcp`).
* Redirect URIs must be `https` (plain `http` only for `localhost`).
* Access tokens live 1 hour, refresh tokens 30 days. A refresh rotates both;
  an old refresh token is dead after use. Revoking either token ends the
  connection.
* Only SHA-256 hashes of codes and tokens are stored. Client secrets are not
  stored at all: they are `HMAC(SECRET_KEY, client_id)`.
* Scopes: `read` (always) and `write` (only if the user ticks it). The scope is
  the upper bound; the user's **current** roles decide on every call. A user
  who loses the quizmaster role, is deactivated or deletes the account loses
  access at once (deleting the account removes all connections).
* Rate limits per IP: 10 registrations per hour, 60 token calls per 5 minutes.
  Clients nobody approved are removed after 7 days; at most 2000 clients.
* The server runs stateless (JSON responses, no MCP sessions), so every app
  replica answers every call.

## API keys work too

Scripts and Claude Code can also use an API key from the public API (#177,
`/quizmaster/api-keys`) as bearer token: `Authorization: Bearer ll_...`.
Such a key stays in its one league and uses the key scopes (`read`,
`nights:write`, `cards:write`) instead of `read`/`write`.

```sh
claude mcp add --transport http leagueledger https://app.leagueledger.net/mcp \
  --header "Authorization: Bearer ll_xxxxxxxx_..."
```

## Tools

All tools use the service layer of the public API (`app/public_api.py`), so
they show exactly what `/api/v1` shows: public leagues, published and planned
nights, no drafts of others, no e-mail addresses. Calls are limited to 600 per
minute and user (per app instance, 429 above that).

| Tool | Needs | What it does |
| --- | --- | --- |
| `whoami` | read | User, kind of connection, permissions, leagues/venues the user manages. |
| `list_leagues` | read | Public leagues; `managed` marks the user's own. |
| `league` | read | One league with pub and seasons. |
| `league_table` | read | Standings (teams, guests, players), like the league page. |
| `list_quiz_nights` | read | Upcoming (planned) or past (published) nights. |
| `quiz_night` | read | One night with all results and round scores. |
| `create_quiz_night` | write / `nights:write` + quizmaster, publican or admin of the league/venue | Plans a night in the season plan; a second call for the same venue and day returns the existing night. Logged in the admin audit with the MCP client. |
| `generate_winner_cards` | write / `cards:write` + right to run the night | The night's four winner cards with QR codes (created once). |
