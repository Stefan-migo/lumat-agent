-- 078_mcp_authorization_codes.sql — single-use authorization codes for the MCP OAuth flow
-- (lumat-mcp S9, S14).
--
-- The code is the one credential the browser carries between /oauth/authorize and
-- /oauth/token, so it is stored the way panel_sessions and mcp_credentials store theirs: the
-- table holds a SHA-256 digest, never the value. Everything the exchange must verify is bound
-- on the row instead of being re-derived later: the client, the exact redirect URI, the user
-- who consented, the PKCE challenge (S256 only), and the RFC 8707 resource that becomes the
-- token's `aud` (S9).
--
-- Short-lived and single-use are data, not policy: `expires_at` is minutes out and
-- `consumed_at` records the one presentation that won, so a second lookups fails closed even
-- across processes. ON DELETE CASCADE on the user FK keeps a deleted user from leaving codes
-- behind.
--
-- No role, whitelist, tool ceiling or scope-derived permission lives here (S7, S12): the row
-- records what the user consented to, and each call resolves permissions from current state.

CREATE TABLE mcp_authorization_codes (
    id bigserial PRIMARY KEY,
    code_hash text NOT NULL UNIQUE,
    client_id text NOT NULL,
    redirect_uri text NOT NULL,
    user_id bigint NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    code_challenge text NOT NULL,
    code_challenge_method text NOT NULL DEFAULT 'S256'
        CONSTRAINT ck_mcp_authorization_codes_method CHECK (code_challenge_method = 'S256'),
    resource text NOT NULL,
    scope text,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    consumed_at timestamptz
);

GRANT SELECT, INSERT, UPDATE, DELETE ON mcp_authorization_codes TO app;
GRANT USAGE, SELECT ON SEQUENCE mcp_authorization_codes_id_seq TO app;

-- Rollback: DROP TABLE mcp_authorization_codes;
