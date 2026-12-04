-- 073_equipment_mention_uniqueness.sql — a conversation may name more than one device and may
-- carry a confirmed row beside a fresh mention. Uniqueness therefore moves from "one row per
-- conversation" to "one unlinked pending mention per conversation and equipment type"; the
-- confirmed row an operator verified never blocks a new mention and is never touched by promotion.

DROP INDEX IF EXISTS uq_customer_equipment_source_conversation;
CREATE UNIQUE INDEX uq_customer_equipment_pending_mention
    ON customer_equipment (source_conversation_id, COALESCE(equipment_type, ''))
    WHERE identification_status = 'pending' AND merged_into_id IS NULL;

-- Rollback: DROP INDEX uq_customer_equipment_pending_mention; CREATE UNIQUE INDEX uq_customer_equipment_source_conversation ON customer_equipment (source_conversation_id) WHERE source_conversation_id IS NOT NULL;
