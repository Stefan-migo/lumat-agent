-- 088_automation_multichannel.sql — send modality and primary channel policy
-- for one-installation-per-recipe multi-channel delivery (Initiative 1 T6; S7, S8, S9, S23).
--
-- Per-channel recipient configuration stays in `automation_installations.parameters`
-- because it is recipe-validated (legacy single-channel rows keep their exact
-- `channel` + `recipient_*` shape). These columns make the engine-level send
-- policy explicit with database-enforced coherence:
--   single       — one enabled channel, no primary_channel;
--   simultaneous — every enabled channel is enqueued;
--   fallback     — one enabled primary_channel is enqueued in T6 and the
--                  secondary channel activation rules arrive in T7.
-- Existing rows receive the non-inventing default `single` with a NULL
-- primary_channel: no channel, recipient, or recipient list is created,
-- rewritten, or backfilled by this migration.

ALTER TABLE automation_installations
    ADD COLUMN send_modality TEXT NOT NULL DEFAULT 'single',
    ADD COLUMN primary_channel TEXT,
    ADD CONSTRAINT ck_automation_installations_send_modality
        CHECK (send_modality IN ('single', 'simultaneous', 'fallback')),
    ADD CONSTRAINT ck_automation_installations_primary_channel
        CHECK (primary_channel IS NULL OR primary_channel IN ('whatsapp', 'email')),
    ADD CONSTRAINT ck_automation_installations_modality_primary_channel
        CHECK ((send_modality = 'fallback') = (primary_channel IS NOT NULL));

-- Rollback: ALTER TABLE automation_installations DROP COLUMN primary_channel, DROP COLUMN send_modality;
