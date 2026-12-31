-- 091_contextual_engine_core.sql — F1-E1 contextual engine core persistence.
--
-- Additive only:
--   * messages.received_at: first verifiable receipt instant at Lumat's ingress
--     boundary. Nullable; legacy rows stay unknown (never backfilled from
--     created_at). Duplicate deliveries and worker retries never overwrite it.
--   * notification_operations.policy_snapshot: frozen effective vigencia policy
--     captured once at the first send attempt (claim), per responsibility.
--   * notification_contexts: one row per operation responsibility; lifecycle
--     pending_activation -> active -> expired, or invalidated/cancelled. The
--     expiry is computed from the frozen snapshot at provider acceptance.
--   * contextual_resolutions: observation-mode resolution log (one row per
--     inbound message); records decisions without mutating business entities.

ALTER TABLE messages
    ADD COLUMN IF NOT EXISTS received_at TIMESTAMPTZ;

ALTER TABLE notification_operations
    ADD COLUMN IF NOT EXISTS policy_snapshot JSONB;

CREATE TABLE notification_contexts (
    id BIGSERIAL PRIMARY KEY,
    operation_id BIGINT NOT NULL REFERENCES notification_operations(id) ON DELETE CASCADE,
    customer_id BIGINT NOT NULL REFERENCES customers(id),
    vigencia_id VARCHAR(64) NOT NULL,
    state VARCHAR(30) NOT NULL DEFAULT 'pending_activation'
        CONSTRAINT ck_notification_contexts_state
        CHECK (state IN ('pending_activation', 'active', 'expired', 'invalidated', 'cancelled')),
    anchor_at TIMESTAMPTZ,
    cap_at TIMESTAMPTZ,
    activated_at TIMESTAMPTZ,
    expires_at TIMESTAMPTZ,
    invalidated_at TIMESTAMPTZ,
    invalidation_reason VARCHAR(120),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_notification_contexts_operation_vigencia
        UNIQUE (operation_id, vigencia_id)
);

CREATE INDEX idx_notification_contexts_customer_state
    ON notification_contexts (customer_id, state);

CREATE INDEX idx_notification_contexts_expires_at
    ON notification_contexts (expires_at)
    WHERE expires_at IS NOT NULL;

CREATE TABLE contextual_resolutions (
    id BIGSERIAL PRIMARY KEY,
    message_id BIGINT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    conversation_id BIGINT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    customer_id BIGINT REFERENCES customers(id),
    received_at TIMESTAMPTZ,
    evaluated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    decision VARCHAR(40) NOT NULL,
    reason_code VARCHAR(80),
    evidence_type VARCHAR(40),
    matched_context_id BIGINT REFERENCES notification_contexts(id) ON DELETE SET NULL,
    details JSONB NOT NULL DEFAULT '{}',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_contextual_resolutions_message UNIQUE (message_id)
);

CREATE INDEX idx_contextual_resolutions_customer_created
    ON contextual_resolutions (customer_id, created_at);

GRANT SELECT, INSERT, UPDATE, DELETE ON notification_contexts TO app;
GRANT USAGE, SELECT ON SEQUENCE notification_contexts_id_seq TO app;
GRANT SELECT, INSERT, UPDATE, DELETE ON contextual_resolutions TO app;
GRANT USAGE, SELECT ON SEQUENCE contextual_resolutions_id_seq TO app;

-- Rollback: DROP TABLE contextual_resolutions;
--           DROP TABLE notification_contexts;
--           ALTER TABLE notification_operations DROP COLUMN policy_snapshot;
--           ALTER TABLE messages DROP COLUMN received_at;
