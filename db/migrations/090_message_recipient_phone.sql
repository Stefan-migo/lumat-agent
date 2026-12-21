-- 090_message_recipient_phone.sql — persist the original outbound recipient (F1 S20/D2).
--
-- Records the exact phone passed to the provider when an outbound message is claimed
-- for delivery, so later retries can detect a changed recipient instead of sending
-- silently to a different number. Nullable and never backfilled: historical rows stay
-- unknown rather than being filled with the current conversation phone. No index is
-- added (the column is only read for a message already loaded by id). Table-level
-- privileges granted in 001/003 already cover new columns (no new grants needed).

ALTER TABLE messages
    ADD COLUMN IF NOT EXISTS recipient_phone VARCHAR(20);

-- Rollback: ALTER TABLE messages DROP COLUMN recipient_phone;
