-- 086_conversation_previous.sql — link a new conversation to the closed thread it continues (F6b S4).
--
-- When a customer writes again after a conversation is closed, `get_or_create_conversation`
-- opens a new row and records the customer's latest closed conversation here. The closed
-- row is never modified; the link lets the bot rebuild the previous thread's summary and
-- last 10 messages into the new conversation's prompt context only.
--
-- Nullable and never backfilled. Table-level privileges granted in 001/003 already cover
-- new columns (no new grants needed).

ALTER TABLE conversations
    ADD COLUMN IF NOT EXISTS previous_conversation_id INTEGER REFERENCES conversations(id);

-- Rollback: ALTER TABLE conversations DROP COLUMN previous_conversation_id;
