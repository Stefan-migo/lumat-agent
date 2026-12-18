-- 085_notification_provider_status.sql — provider delivery state for
-- notification operations and attempts (F4 S2).
--
-- Meta delivery status callbacks can now be correlated to the attempt that
-- produced the wamid (`notification_attempts.external_id`). The provider's own
-- axis (sent/delivered/read/failed) lives next to the operation's state machine
-- instead of overwriting it: `notification_operations.status` and
-- `notification_attempts.status` keep meaning what they already mean.
--
-- Columns are nullable and never backfilled. Table-level privileges granted in
-- 013_h3_notifications.sql already cover new columns.

ALTER TABLE notification_operations
    ADD COLUMN provider_status TEXT,
    ADD COLUMN provider_error TEXT,
    ADD COLUMN provider_status_at TIMESTAMPTZ;

ALTER TABLE notification_attempts
    ADD COLUMN provider_status TEXT,
    ADD COLUMN provider_error TEXT,
    ADD COLUMN provider_status_at TIMESTAMPTZ;

CREATE INDEX idx_notification_attempts_external_id
    ON notification_attempts (external_id)
    WHERE external_id IS NOT NULL;

-- Rollback: DROP INDEX idx_notification_attempts_external_id;
--           ALTER TABLE notification_attempts
--               DROP COLUMN provider_status, DROP COLUMN provider_error,
--               DROP COLUMN provider_status_at;
--           ALTER TABLE notification_operations
--               DROP COLUMN provider_status, DROP COLUMN provider_error,
--               DROP COLUMN provider_status_at;
