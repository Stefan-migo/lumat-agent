"""The MCP surface of Lumat (lumat-mcp S1, S2, S7).

The server exposes the assistant's read-only tools to a personal agent (v1: ChatGPT) over a
remote URL, authenticated with OAuth. Two roles are separated on purpose (S7):

* **resource server** — this package. It publishes its own RFC 9728 metadata, challenges an
  unauthenticated caller with `WWW-Authenticate`, and binds every token to its own identifier.
* **authorization server** — Lumat itself (S9), which is why the issuer in the metadata is a
  Lumat URL and not a third party's.

`app/mcp/oauth/` holds the resource server's OAuth plumbing. `app/mcp/server.py` (transport,
`server/discover`, `tools/list`, `tools/call`) and `app/mcp/catalog.py` / `adapter.py` are T7/T8
and do not exist yet; nothing here may depend on them, and the tests that import them are
expected to stay red until then.
"""

# The one protected path of the MCP server, and the placeholder that answers it in this unit.
# T7 owns the real transport at this path: it replaces the placeholder route in
# `app/mcp/oauth/__init__.py` and keeps reading the identifier from
# `metadata.resource_identifier()`, so the URL a client sees never moves.
MCP_PATH = "/mcp"
