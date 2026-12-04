ALTER TABLE automation_installations
    ADD COLUMN removed_at TIMESTAMPTZ,
    ADD COLUMN removed_by VARCHAR(100);

ALTER TABLE automation_rules
    ADD COLUMN removed_at TIMESTAMPTZ,
    ADD COLUMN removed_by VARCHAR(100);

ALTER TABLE automation_installations
    DROP CONSTRAINT automation_installations_recipe_id_key;
CREATE UNIQUE INDEX uq_automation_installations_live_recipe
    ON automation_installations (recipe_id)
    WHERE removed_at IS NULL;

GRANT UPDATE ON automation_installations, automation_rules TO app;

-- Rollback: DROP INDEX uq_automation_installations_live_recipe; ALTER TABLE automation_installations ADD CONSTRAINT automation_installations_recipe_id_key UNIQUE (recipe_id); ALTER TABLE automation_installations DROP COLUMN removed_at, DROP COLUMN removed_by; ALTER TABLE automation_rules DROP COLUMN removed_at, DROP COLUMN removed_by;
