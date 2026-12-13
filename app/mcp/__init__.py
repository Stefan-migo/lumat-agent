"""The MCP surface of Lumat (lumat-mcp S1, S2, S7).

The server exposes the assistant's read-only tools to a personal agent (v1: ChatGPT) over a
remote URL, authenticated with OAuth. Two roles are separated on purpose (S7):

* **resource server** — this package. It publishes its own RFC 9728 metadata, challenges an
  unauthenticated caller with `WWW-Authenticate`, and binds every token to its own identifier.
* **authorization server** — Lumat itself (S9), which is why the issuer in the metadata is a
  Lumat URL and not a third party's.

`app/mcp/oauth/` holds the resource server's OAuth plumbing. `app/mcp/server.py` is the
Streamable HTTP + JSON-RPC transport (`server/discover`, `tools/list`, `tools/call`),
`app/mcp/catalog.py` projects the closed S11 catalog (and its per-connection view), and
`app/mcp/adapter.py` translates a call into the shared `execute_tool` signature. `MCP_PATH`
below is owned by exactly one router: the transport's. The OAuth router serves only the
discovery documents and the authorize/token endpoints, and declares no `/mcp` route of its own.
"""

# The one protected path of the MCP server. It is also the path of the RFC 9728 resource
# identifier, so a client that sees this value in a document or a challenge can call it.
MCP_PATH = "/mcp"
