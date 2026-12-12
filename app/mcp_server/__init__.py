"""MCP server for LeagueLedger (#178).

``/mcp`` speaks MCP over Streamable HTTP (stateless JSON responses, so either
app replica can answer). Access needs an OAuth token that LeagueLedger issues
itself (``app.mcp_server.oauth``); the user signs in with their normal login
and approves the client on ``/mcp/consent``.

Off unless ``MCP_ENABLED`` is true. See docs/integrations/mcp.md.
"""
from __future__ import annotations

import os


def mcp_enabled() -> bool:
    return os.getenv("MCP_ENABLED", "").strip().lower() in ("1", "true", "yes", "on")
