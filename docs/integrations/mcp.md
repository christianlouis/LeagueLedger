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
come with Alembic revision `0017_mcp_oauth`.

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

## Tools

| Tool | Scope | What it does |
| --- | --- | --- |
| `whoami` | read | Signed-in user, permissions of the connection, leagues/venues the user manages. |
| `list_leagues` | read | Public leagues with slug; `managed` marks the user's own. |
| `league_table` | read | Public standings (teams, players) and next nights, like `/api/public/leagues/<slug>/standings`. |

More read tools (#282) and the write tools (#283: create quiz nights, enter
results, winner cards/QR sets) follow; they only act inside leagues and venues
where the user is admin, quizmaster or publican.
