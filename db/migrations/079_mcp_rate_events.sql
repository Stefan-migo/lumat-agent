-- 079_mcp_rate_events.sql — the MCP surface's rolling quota window, in the database
-- (lumat-mcp S20).
--
-- A quota kept in the process is not a quota: it resets on restart and every worker keeps
-- its own copy. The webhook's in-memory limiter (app/webhook/ingest.py) is the pattern this
-- table exists to *not* repeat, so each counted request is a row and the window is a
-- timestamp comparison against `now() - interval '1 minute'`.
--
-- One row per counted request: the bucket key (a connection, or an IP for a caller with no
-- credential) and when it happened. No tool name, no credential, no client identity — the
-- quota needs arithmetic, not history.
--
-- `connection_id` is nullable because the unauthenticated bucket is keyed by IP. When it is
-- present it is there so the row dies with the connection: ON DELETE CASCADE means a
-- deleted connection leaves no quota rows behind, and the test harness's
-- `TRUNCATE users CASCADE` reaches this table too.
--
-- The app role needs DELETE: rows are swept as the window moves, and the counter is
-- maintained by the request path, never by an operator.

CREATE TABLE mcp_rate_events (
    id bigserial PRIMARY KEY,
    bucket text NOT NULL,
    connection_id bigint REFERENCES mcp_connections(id) ON DELETE CASCADE,
    occurred_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX idx_mcp_rate_events_bucket
    ON mcp_rate_events (bucket, occurred_at);

CREATE INDEX idx_mcp_rate_events_expiry
    ON mcp_rate_events (occurred_at);

GRANT SELECT, INSERT, DELETE ON mcp_rate_events TO app;
GRANT USAGE, SELECT ON SEQUENCE mcp_rate_events_id_seq TO app;

-- Rollback: DROP TABLE mcp_rate_events;
