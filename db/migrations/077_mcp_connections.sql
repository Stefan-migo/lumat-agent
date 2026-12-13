-- 077_mcp_connections.sql — persistent OAuth connections for the MCP surface, plus the
-- per-user eligibility flag an admin toggles (lumat-mcp S10, S14, S18).
--
-- A connection is identified by (user, client) and scoped to a project. Credentials are
-- opaque tokens stored only as SHA-256 hashes, following panel_sessions: the access
-- credential lives minutes, and the refresh credential is single-use and rotated, so the
-- rotated hash is kept in its own revoked row and presenting it again is detectable reuse
-- that revokes the whole connection.
--
-- The connection carries no role, whitelist, tool ceiling or cost flag (S7): those resolve
-- per call from current server state. `project_id` is nullable because `default` is the
-- legacy business namespace with no project row (S18). ON DELETE CASCADE on that FK is
-- deliberate: deleting a project deletes its connections, so a connection fails closed
-- instead of surviving as a pointer to a deleted row or silently becoming `default`.

ALTER TABLE users
    ADD COLUMN mcp_enabled boolean NOT NULL DEFAULT false;

CREATE TABLE mcp_connections (
    id bigserial PRIMARY KEY,
    user_id bigint NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    client_id text NOT NULL,
    client_name text,
    project_id bigint REFERENCES projects(id) ON DELETE CASCADE,
    created_at timestamptz NOT NULL DEFAULT now(),
    last_used_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    revoked_at timestamptz
);

CREATE UNIQUE INDEX uq_mcp_connections_live_identity
    ON mcp_connections (user_id, client_id)
    WHERE revoked_at IS NULL;

CREATE TABLE mcp_credentials (
    id bigserial PRIMARY KEY,
    connection_id bigint NOT NULL REFERENCES mcp_connections(id) ON DELETE CASCADE,
    kind text NOT NULL CONSTRAINT ck_mcp_credentials_kind CHECK (kind IN ('access', 'refresh')),
    token_hash text NOT NULL UNIQUE,
    created_at timestamptz NOT NULL DEFAULT now(),
    last_used_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    revoked_at timestamptz,
    replaced_by_hash text
);

CREATE INDEX idx_mcp_credentials_connection
    ON mcp_credentials (connection_id);

GRANT SELECT, INSERT, UPDATE, DELETE ON mcp_connections, mcp_credentials TO app;
GRANT USAGE, SELECT ON SEQUENCE mcp_connections_id_seq, mcp_credentials_id_seq TO app;

-- Rollback: DROP TABLE mcp_credentials; DROP TABLE mcp_connections; ALTER TABLE users DROP COLUMN mcp_enabled;
