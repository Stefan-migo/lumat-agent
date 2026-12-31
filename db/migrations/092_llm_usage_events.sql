-- 092_llm_usage_events.sql — economic measurement ledger (F4.1 S1–S6, F4.2 S14/S15).
--
-- Additive only: the operational control columns (messages.cost_llm,
-- internal_chat_messages.cost_llm) are untouched and remain the sole source of
-- guardrails and owner alerts. This table is the report-oriented measurement
-- ledger: one row per LLM call, with the rate snapshot applied at write time so
-- later price changes never rewrite history. No prompts, responses, conversation
-- content, credentials or API keys are stored. No backfill is performed.
--
-- The two partial indexes were evaluated on the real query pattern with a
-- disposable 40k-row dataset in the test database (EXPLAIN ANALYZE, BUFFERS):
-- messages range aggregation went from a Seq Scan (~8.9 ms, 964 buffers) to an
-- Index Scan (~4.8 ms, 125 buffers); meta aggregation from ~6.2 ms/964 buffers
-- to ~2.4 ms/147 buffers; internal assistant legacy aggregation from ~9.7 ms/
-- 1576 buffers to ~6.5 ms/193 buffers.

CREATE TABLE llm_usage_events (
    id BIGSERIAL PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    origin TEXT NOT NULL,
    purpose TEXT,
    provider TEXT,
    model TEXT,
    prompt_tokens INTEGER,
    completion_tokens INTEGER,
    cost_usd NUMERIC(12, 6),
    rate_in_per_1m NUMERIC(12, 6),
    rate_out_per_1m NUMERIC(12, 6),
    rate_source TEXT,
    rate_effective_date DATE,
    dedupe_key TEXT NOT NULL UNIQUE,
    message_id BIGINT
);

CREATE INDEX idx_messages_cost_history_created_at
    ON messages (created_at)
    WHERE cost_llm IS NOT NULL OR cost_meta IS NOT NULL;

CREATE INDEX idx_internal_chat_messages_cost_history_created_at
    ON internal_chat_messages (created_at)
    WHERE cost_llm IS NOT NULL OR assistant_metadata ? 'cost_calls';

CREATE INDEX idx_llm_usage_events_message_id
    ON llm_usage_events (message_id)
    WHERE message_id IS NOT NULL;

GRANT SELECT, INSERT, UPDATE, DELETE ON llm_usage_events TO app;
GRANT USAGE, SELECT ON SEQUENCE llm_usage_events_id_seq TO app;

-- Rollback: DROP INDEX idx_llm_usage_events_message_id;
--           DROP INDEX idx_internal_chat_messages_cost_history_created_at;
--           DROP INDEX idx_messages_cost_history_created_at;
--           DROP TABLE llm_usage_events;
