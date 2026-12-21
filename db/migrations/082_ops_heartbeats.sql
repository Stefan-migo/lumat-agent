-- 082_ops_heartbeats.sql — persistent worker/sweep heartbeats for ops observability.
--
-- One row per process (`process` is the primary key) so an upsert is idempotent and two
-- concurrent cron runs of the same process cannot create duplicate rows. The row stores the
-- latest cycle's start/finish, the last successful finish, the last error and a small JSON
-- detail payload. No historical rows are purged here (S7/S9).

CREATE TABLE ops_heartbeats (
    process text PRIMARY KEY,
    last_started_at timestamptz,
    last_finished_at timestamptz,
    last_ok_at timestamptz,
    last_error text,
    last_detail jsonb NOT NULL DEFAULT '{}'::jsonb,
    updated_at timestamptz NOT NULL DEFAULT now()
);

GRANT SELECT, INSERT, UPDATE, DELETE ON ops_heartbeats TO app;

-- Rollback: DROP TABLE ops_heartbeats;
