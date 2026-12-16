-- 083_automation_activation.sql — record the last manual activation of an installation.
--
-- Configuration and activation are separate: installing a recipe leaves it inactive.
-- `activated_at` is nullable so disabled and uninstalled installations keep their last
-- activation timestamp; existing live enabled installations are backfilled from their
-- last update, falling back to creation time.

ALTER TABLE automation_installations
    ADD COLUMN activated_at TIMESTAMPTZ;

UPDATE automation_installations
SET activated_at = COALESCE(updated_at, created_at)
WHERE enabled AND removed_at IS NULL;

-- Rollback: ALTER TABLE automation_installations DROP COLUMN activated_at;
