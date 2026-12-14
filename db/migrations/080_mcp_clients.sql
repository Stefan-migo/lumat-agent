-- 080_mcp_clients.sql — OAuth clients registered dynamically (RFC 7591) with Lumat as
-- authorization server (lumat-mcp S23).
--
-- Why this table exists: ChatGPT offers no field to load a pre-registered `client_id`, so the
-- connector identifies itself by dynamic client registration. The decision (S23, replacing the
-- DCR/CIMD exclusion of S22) is *registration under a host allowlist*, not open registration:
-- a redirect URI is only accepted when its host is in MCP_DCR_REDIRECT_HOSTS, which is why a
-- row here is far narrower than RFC 7591 allows.
--
-- What a row is: an identity, not a credential. The client is public — there is no
-- `client_secret` column because there is no secret; `token_endpoint_auth_method` is `none` for
-- every registered client. `redirect_uris` is JSONB because the registered set is compared as a
-- list of exact strings (no prefix match, no wildcard: a laxer comparison is how a validated
-- redirect becomes an open one) and is read as a whole, never queried by element.
--
-- `revoked_at` is the per-client switch S14 asks for: a revoked client resolves to nothing, so
-- it cannot authorize and cannot exchange a code — deleting the connection of one user must not
-- touch the client, and revoking the client must not silently revive by re-registering (a new
-- registration produces a new `client_id`).
--
-- `last_used_at` is nullable on purpose: "never used yet" is a real state for a client that
-- just registered, and rendering it as the epoch is the bug T13 fixed elsewhere.
--
-- Rollback: DROP TABLE mcp_clients;

CREATE TABLE mcp_clients (
    id bigserial PRIMARY KEY,
    client_id text NOT NULL UNIQUE,
    client_name text,
    redirect_uris jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    last_used_at timestamptz,
    revoked_at timestamptz
);

CREATE INDEX idx_mcp_clients_created_at
    ON mcp_clients (created_at);

GRANT SELECT, INSERT, UPDATE, DELETE ON mcp_clients TO app;
GRANT USAGE, SELECT ON SEQUENCE mcp_clients_id_seq TO app;
